"""The gate ends a ``$(…)`` where zsh does, so nothing after it is lost.

``live_run._close`` ended an unquoted ``$(…)`` at the first bare ``)``. A ``case`` pattern has one of its own, and so
may a ``${…}``: in ``cat $(case 1 in 1) true;; esac) knowledge-base/people/sam.md`` the gate took ``$(case 1 in 1)``
for the substitution and lost the file after it, while zsh printed the note. ``_close`` now follows ``case`` and
``${…}`` as zsh's lexer does, and fails closed on a form it can't place.

Each form the gate must deny is run in the real zsh too, with the options a run's shell sets: it does print a
stand-in note there. Synthetic vault only. tests/unit/test_hook_prefilter_differential.py holds the shell pre-filter
to sending every MUST_DENY form to Python.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from scout.hooks import kb_read_gate as gate
from tests.unit.test_hooks_kb_read_gate import RUN, _denied, _payload

# The options a run's shell sets before it evaluates a command (Claude Code's shell snapshot).
_RUN_SETOPTS = "setopt NO_EXTENDED_GLOB NO_BARE_GLOB_QUAL NO_BRACE_CCL NO_MAGIC_EQUAL_SUBST NO_RC_QUOTES NO_EQUALS"
_STAND_IN = "stand-in note text"
_NOTE = "knowledge-base/people/sam.md"

READERS = ["cat", "head -n 5", "tail -n 5", "sed -n 1p", "grep ''", "awk 1", "sort", "nl"]
# Substitutions with a `)` before their last one; each prints nothing, or a word that names no file.
CASES = [
    "$(case 1 in 1) true;; esac)",
    "$(case 1 in 1|2) true;; esac)",
    "$(case 1 in 2) :;; 1) true;; esac)",
    "$(case 1 in\n1) true;;\nesac)",
    "$(case 1 in\n  2)\n    :\n    ;;\n  1)\n    true\n    ;;\nesac\n)",
    "$(case 1 in 1) true; esac)",
    "$(case 1 in 1) true;& 2) true;; esac)",
    "$(case 1 in 1) true;| 2) true;; esac)",
    "$(case 1 in (2) :;; 1) true;; esac)",
    '$(case "1" in "1") true;; esac)',
    "$(case ')' in 1) true;; esac)",
    "$(case 1 in 1) case 2 in 2) true;; esac;; esac)",
    "$(case 1 in 1) (true);; esac)",
    "$(case 1 in 1) : $(true);; esac)",
    "$(case 1 in 1) { true; };; esac)",
    "$(case 1 { 1) true;; })",
    "$(case 1 { 1) { true; };; })",
    "$(true; case 1 in 1) true;; esac)",
    "$(true && case 1 in 1) true;; esac)",
    "$(true | case 1 in 1) true;; esac)",
    "$(! case 1 in 1) true;; esac)",
    "$(if true; then case 1 in 1) true;; esac; fi)",
    "$(for i in 1; do case $i in 1) true;; esac; done)",
    "$({ case 1 in 1) true;; esac; })",
    "$((case 1 in 1) true;; esac) )",
    "$(f() { case $1 in 1) true;; esac; }; f 1)",
    "$(f() case $1 in 1) true;; esac; f 1)",
    "$(case $(case 1 in 1) echo 1;; esac) in 1) true;; esac)",
    "$(true 2>&1; case 1 in 1) true;; esac)",
    "$(true &>/dev/null; case 1 in 1) true;; esac)",
]
BRACES = [
    "$(: ${z:-)})",
    '$(: ${z:-")"})',
    "$(: ${z:-')'})",
    "$(: ${z:-\\)})",
    "$(: ${z#)})",
    "$(: ${z:-${y:-)}})",
    '$(: "${z:-")"}")',
    '$(: "${z:-"a)"}")',
    '$(: "${z:-"${y:-")"}"}")',
    "$(: ${z:-$(case 1 in 1) true;; esac)})",
]
OTHERS = [
    "$(true # it's )\n)",
    "$(true # a ) b\n)",
    "$(: $'\\')')",
    "$(: \"$(: $'\\')')\")",
    "$(: <<E\n)\nE\n)",
    "$(: <<'E'\nit's (\nE\n)",
    "$(: $(( (1)+1 )) )",
    "$(: $((1<<2)) )",
    "$(: <(case 1 in 1) true;; esac))",
    "<(case 1 in 1) true;; esac)",
    "=(case 1 in 1) true;; esac)",
    # `case` as a plain argument is no keyword: the `)` ends the substitution
    "$(: case 1 in 1)",
    "$(: >/dev/null case 1 in 1)",
    "$(: &>/dev/null case 1 in 1)",
]
PROBES = [
    f"cat $(: ${{z:-{{a}}b)}}) {_NOTE}",
    f"cat $({{case 1 in 1) true;; esac}}) {_NOTE}",
    f"cat $(repeat 1 case 1 in 1) true;; esac) {_NOTE}",
    f"cat $(for i (1) case 1 in 1) true;; esac) {_NOTE}",
    f"cat $(case 1 in (1|2)*) true;; esac) {_NOTE}",
    f"cat $(case 1 in 1) : ;; esac # it's )\n) {_NOTE}",
    f"cat $(a=(1 2); case 1 in 1) true;; esac) {_NOTE}",
    f"cat $([[ 1 == (1|2) ]] && case 1 in 1) true;; esac) {_NOTE}",
    f'echo "${{z:-"it\'s $(cat {_NOTE})"}}"; echo "\'"',
    f"cat $(a=(1 # it's )\n2); case 1 in 1) true;; esac) {_NOTE}",
    f"cat $(true && \\\n case 1 in 1) true;; esac) {_NOTE}",
    f"cat $( (( (1)+1 )); case 1 in 1) true;; esac) {_NOTE}",
    f"(true)# it's\ncat {_NOTE} # '",
    f"case 1 in 1)# it's\ncat {_NOTE};; esac # '",
    f"echo $( (true)# it's )\ncat {_NOTE}) # '",
    f"x=a; cat $(( #x )) {_NOTE}",
    f"x=a; (( #x )) && cat {_NOTE}",
    f"cat ${{z:- #}} {_NOTE}",
    f"echo ${{z/ #a/b}} $(cat {_NOTE})",
    f'cat "${{z:- #}}" {_NOTE}',
    f": ${{z:- #}}; $'\\x63at' {_NOTE}",
    f"echo \\${{ # it's\ncat {_NOTE} # '}}",
    f"echo $$${{z:- #}} $(cat {_NOTE})",
    f"echo \\$${{z:- #}} $(cat {_NOTE})",
    f"setopt extendedglob; cat (#i)DOCS/a.md {_NOTE}",
    f"setopt extendedglob; cat $(: (#i)DOCS) {_NOTE}",
]
# Refused for caution: zsh reads each as an error, but a reader that took the `#` for text would lose a line.
CAUTION = [
    f"echo $${{ # it's\ncat {_NOTE} # '}}",
    f"echo ${{ # it's\ncat {_NOTE} # '",
    f"cat ${{z:- # it's}} {_NOTE} # '",
]
MUST_DENY = [
    *PROBES,
    *[f"{reader} {CASES[0]} {_NOTE}" for reader in READERS],
    *[f"cat {form} {_NOTE}" for form in (*CASES[1:], *BRACES, *OTHERS)],
    f"x=$(case 1 in 1) true;; esac) cat {_NOTE}",
    f"x=$(case 1 in 1) true;; esac); cat {_NOTE}",
    f'echo "$(case 1 in 1) true;; esac)"; cat {_NOTE}',
    f'cat "$(case 1 in 1) true;; esac)" {_NOTE}',
    f"echo $(case 1 in 1) cat {_NOTE};; esac)",
    f"echo $(case 1 in 1) true;; esac; cat {_NOTE})",
    f"echo $(case 1 in 1) true;; esac) $(cat {_NOTE})",
    f"eval 'cat $(case 1 in 1) true;; esac) {_NOTE}'",
    f"zsh -fc 'cat $(case 1 in 1) true;; esac) {_NOTE}'",
    # a here-document opened in a substitution that closes on the same line: the lines below are commands
    f"echo $(case 1 in 1) : <<E;; esac)\ncat {_NOTE}\nE",
]
MUST_PASS = [
    "echo $(case 1 in 1) true;; esac) docs/a.md",
    "x=$(case $1 in a) echo b;; *) echo c;; esac); ls",
    'echo "$(case $(uname) in Darwin) echo mac;; *) echo other;; esac)"',
    "x=$(case $1 in\n  a|b) echo b;;\n  (c) echo c;;\n  *)\n    echo d\n    ;;\nesac); ls docs",
    "echo $(echo ${z:-)}) docs",
    "echo ${z:- #} docs # a note",
    "n=$(( 16#ff )); echo $n",
    "echo ${#PATH} $# ${x#*/} # it's",
    "f=x.tar.gz; echo ${f%%.*} ${f##*/}",
    "echo $$ ${z:-a} \\${ # a note",
    "echo $(echo ${json:-{}})",
    'echo $(echo "${json:-{}}")',
    'echo $(echo "${1:?it\'s missing}")',
    "echo $(echo ${x//(a|b)/_})",
    "echo $(echo in case x)",
    "n=$(( (1 + 2) * 3 )); echo $n",
    "d=$(date +%F); ls docs",
    "echo $(( $(ls docs | wc -l) + 1 ))",
    "echo $(echo a # it's (a) note\n) b",
    "cat <<'EOF'\n$(case 1 in\nEOF\nls",
]


@pytest.fixture
def vault(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    v = tmp_path / "vault"
    (v / "knowledge-base" / "people").mkdir(parents=True)
    (v / _NOTE).write_text(f"{_STAND_IN}\n")
    (v / "docs").mkdir()
    (v / "docs" / "a.md").write_text("plain\n")
    (v / "scout-config.yaml").write_text("user: {}\n")
    monkeypatch.setenv("SCOUT_DATA_DIR", str(v))
    return v


def _run(vault: Path, command: str):
    return gate.run(stdin=_payload("Bash", {"command": command}, vault), env=RUN)


# The write gate reads the same walk: a write after the substitution is judged too.
WRITES = [
    "cp docs/a.md $(case 1 in 1) true;; esac) .claude/settings.json",
    "echo x | tee $(case 1 in 1) true;; esac) knowledge-base/from-agents/a/x.md",
    "touch $(: ${z:-)}) .claude/settings.json",
]


@pytest.mark.parametrize("command", [*MUST_DENY, *CAUTION, *WRITES])
def test_a_read_after_a_substitution_is_denied(vault: Path, command: str) -> None:
    assert _denied(_run(vault, command))


@pytest.mark.parametrize("command", MUST_PASS)
def test_an_ordinary_substitution_stays_allowed(vault: Path, command: str) -> None:
    assert _run(vault, command) is None


@pytest.mark.parametrize("command", MUST_DENY)
def test_each_form_prints_the_note_in_the_real_shell(vault: Path, command: str) -> None:
    if shutil.which("zsh") is None:
        pytest.skip("needs zsh")
    argv = ["zsh", "-f", "-c", f'{_RUN_SETOPTS}\neval "$1"', "zsh", command]
    env = {"PATH": "/usr/bin:/bin"}
    done = subprocess.run(
        argv, cwd=vault, env=env, capture_output=True, text=True, timeout=30, check=False, stdin=subprocess.DEVNULL
    )
    assert _STAND_IN in done.stdout, done.stderr
