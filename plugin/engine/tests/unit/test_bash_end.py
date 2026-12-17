"""The gate ends a ``$(…)``, a string and a ``${…}`` where bash 3.2 (macOS's /bin/bash) does.

``live_run._bash_close`` follows that shell's own scan for the closing character. ENDS was recorded from the real one,
so it holds the scan everywhere; where /bin/bash is 3.2, the list and random texts are put to it again. Parse only
(``bash -n``): nothing here runs. A ``$(…)`` in a string is the exception: bash looks for its end once more when it
runs the command, and only then minds comments, so RUN_ENDS holds what it prints after that end.
"""

from __future__ import annotations

import random
import subprocess
from pathlib import Path

import pytest

from scout.kb import live_run

# Each kind of :func:`live_run._close_at`: what opens it, and what finishes the line after its closing character.
OPENED = {
    ")": ("x $(", ""),
    "}": ("x ${", ""),
    '}"': ('x "${', '"'),
    '"': ('x "', ""),
    "`": ("x `", ""),
    "]": ("x $[", ""),
}
# What follows the opener, and the index of what closes it: the text's length where nothing does.
ENDS = [
    (')', 'case 1 in 1) a;; esac)', 11),
    (')', '${z:-)} b)', 5),
    (')', '${z:- #)}\n) b)', 10),
    (')', 'a # )\n)', 6),
    (')', 'a;# )\n)', 4),
    (')', 'a\\ # )\n)', 7),
    (')', '# )\n)', 4),
    (')', '\\\n# )\n)', 6),
    (')', 'a # b\\\n) c\n)', 11),
    (')', 'cat <<E\n)\nE\n)', 8),
    (')', "a '(' ) b)", 6),
    (')', 'a \\( ) b)', 5),
    (')', 'a "$(b ")")" )', 13),
    (')', 'a `)` )', 6),
    (')', '(a) (b) )', 8),
    (')', "a $'\\')' )", 9),
    (')', 'x=${#y} )', 8),
    (')', 'a', 1),
    (')', '(a)', 3),
    (')', "'", 1),
    (')', '\nE\n)";;\\)', 3),
    (')', '; # x=(}$[)', 11),
    (')', '\\ ))#${z:-)', 2),
    (')', '(($(${z:-\\true)`$(()', 20),
    (')', 'case x in x) ;;{")${#z}\'))', 11),
    (')', '${#z}${#z}`\\ )', 14),
    (')', ');];)', 0),
    (')', '))${true))', 0),
    ('}', 'z:-a}', 4),
    ('}', 'z:-{} }', 4),
    ('}', 'z:-${y}} }', 7),
    ('}', "z:-'}' }", 7),
    ('}', 'z:-"}" }', 7),
    ('}', 'z:-$(}) }', 5),
    ('}', '#z}', 2),
    ('}', 'z:-\\}}', 5),
    ('}', 'z# } }', 3),
    ('}', 'z:-`}` }', 7),
    ('}', ' esac\\case x in x)  #  ;${#z}}', 29),
    ('}', '{");;\\\n }', 9),
    ('}', 'x=(}atrue}', 3),
    ('}', '<<E\na}x=($#;;}', 5),
    ('}', "${z:-a '$#{$(;)}", 16),
    ('}', '$((${#z}#a}', 10),
    ('}', '$((})\nE\n\\ case x in x) "esac}', 3),
    ('}', '\\\n } # ) a}', 3),
    ('}"', 'z:-a}', 4),
    ('}"', "z:-'}' }", 7),
    ('}"', 'z:-"}" }', 7),
    ('}"', 'z:-$(}) }', 5),
    ('}"', 'z:-{} }', 4),
    ('}"', "$'$($#x=(<<E\n}", 14),
    ('}"', ' \\\n${#z}\\ }', 10),
    ('}"', '|)x=(;;;;${#z}}', 14),
    ('}"', '\'`"$[ $#`}', 10),
    ('}"', ' \\\n$\\ `;))esac$#}', 17),
    ('}"', ' )\\ )}', 5),
    ('}"', ' x=($($[\nE\n}', 11),
    ('}"', '  (true{)))${z:-\\ }', 19),
    ('"', 'a"', 1),
    ('"', 'a\\" b"', 5),
    ('"', 'a $(b ")" c) "', 13),
    ('"', 'a ${z:-"b"} "', 12),
    ('"', 'a \' b"', 5),
    ('"', 'a `"` "', 6),
    ('"', 'a $(b "c" "', 11),
    ('"', 'a $[ "1" ] "', 11),
    ('"', 'a$\'$|\\ ""', 7),
    ('"', 'a($\'})"', 6),
    ('"', '|$`${#z}"', 9),
    ('"', '$((\n$((\\]a"', 11),
    ('"', '${z:- # ${#z})||"', 17),
    ('"', '\\ true${"', 9),
    ('"', '\\<<E\n$#$[$[\\\n$\'${#z}$"', 22),
    ('"', 'true) |"', 7),
    ('`', 'a`', 1),
    ('`', 'a \\` b`', 6),
    ('`', "a '`' `", 3),
    ('`', 'a "`" `', 3),
    ('`', 'a $(`) `', 4),
    ('`', '# a` b`', 3),
    ('`', "\\  # (\\'{a$'``", 12),
    ('`', '`#\n|$(("#\\ ;`', 0),
    ('`', ';;$[\\\n ))${#z}`', 14),
    ('`', ' \\\n$(($#$#$#$((a))`', 18),
    ('`', 'esac`{a"$;;\nE\n`', 4),
    ('`', '|\\\n$(x=(<<E\n`', 12),
    ('`', '\\\n\\ esac$#esac$((`', 17),
    ('`', "$'${#z}<<E\n`", 11),
    (']', '1 + 2]', 5),
    (']', 'a[1] + 2]', 8),
    (']', "'1]' ]", 5),
    (']', '(]) ]', 1),
    (']', '$(]) ]', 2),
    (']', '])) # <<E\n)$\\${#z}}]', 0),
    (']', "$'( # {<<E\n`a$((]", 17),
    (']', '$(()\\ }(]', 8),
    (']', "\\'esacx=($(\nE\ncase x in x) ]", 27),
    (']', 'x=(x=("${#z}\\\n]$(${z:-]', 23),
    (']', 'true\\ (]`${#z}]', 7),
    (']', '\\;; # $#]', 8),
    (']', "${z:-${z:- # ${#z}';)\nE\n)]", 26),
]  # fmt: skip
# What follows `"$(exit`, and what bash prints of it: the string's text after the substitution's end.
RUN_ENDS = [
    (' )x', 'x'),
    (' a\\ #b )\n) x', ' x'),
    (' ${z:- #b})\n) x', ' x'),
    ('\n# )\n)x', 'x'),
    (' a;# ) x\n)', ' x\n)'),
    (' a # b )\n # c )\n) x', ' x'),
    (' $(true a\\ #b )\n) ) x', ' x'),
    (' case 1 in 1) x', ' x'),
    (' ${z:-)} x', '} x'),
    (" '(' ) x", ' x'),
    (' \\( ) x', ' x'),
    (' (a) (b) ) x', ' x'),
    (' $(true # )\n) ) x', ' x'),
    ('\ncat <<E\n)x', 'x'),
    ('\n\\\n# )\n) x', ' x'),
]  # fmt: skip
PIECES = [
    "a", " ", " ", "\n", "#", " # ", "\\", "\\ ", "\\\n", "'", '"', "`", "(", ")", ")", "{", "}", "${z:-", "$(", "$((",
    "))", "$[", "]", "$'", "$", ";", "|", "<<E\n", "\nE\n", "case x in x) ", ";;", "esac", "x=(", "$#", "${#z}",
]  # fmt: skip


@pytest.mark.parametrize(("kind", "text", "end"), ENDS)
def test_the_recorded_end_is_found(kind: str, text: str, end: int) -> None:
    opened = OPENED[kind][0]
    assert live_run._bash_close(opened + text, len(opened), kind) == (len(opened) + end, False)


@pytest.mark.parametrize(("text", "printed"), RUN_ENDS)
def test_the_recorded_end_in_a_string_is_found(text: str, printed: str) -> None:
    command = f'printf %s "$(exit{text}"'
    end = live_run._bash_close(command, command.index("exit"), ')"')[0]
    assert command[end + 1 : -1] == printed


def test_the_real_bash_3_2_runs_it_to_there() -> None:
    _needs_bash_3_2()
    for text, printed in RUN_ENDS:
        argv = ["/bin/bash", "--norc", "-c", f'printf %s "$(exit{text}"']  # nothing after `exit` runs
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=60, check=False, env={"PATH": "/nowhere"},
            stdin=subprocess.DEVNULL,
        )  # fmt: skip
        assert done.stdout == printed, (text, done.stderr)


def _needs_bash_3_2() -> None:
    bash = Path("/bin/bash")
    if not bash.exists() or "version 3.2" not in subprocess.run(
        [bash, "--version"], capture_output=True, text=True, check=False
    ).stdout:  # fmt: skip
        pytest.skip("needs bash 3.2")


def _real_end(kind: str, text: str) -> int:
    """Where bash stops asking for more: at the first closing character that leaves nothing open."""
    opened, after = OPENED[kind]
    for at, c in enumerate(text):
        if c != kind[0]:
            continue
        argv = ["/bin/bash", "-n", "-c", opened + text[: at + 1] + after]
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=60, check=False)
        if "looking for matching" not in done.stderr and "unexpected EOF" not in done.stderr:
            return at
    return len(text)


@pytest.mark.parametrize("kind", OPENED)
def test_the_real_bash_3_2_ends_it_there(kind: str) -> None:
    _needs_bash_3_2()
    recorded = {text: end for k, text, end in ENDS if k == kind}
    assert {text: _real_end(kind, text) for text in recorded} == recorded
    rng = random.Random(1082)
    made = ["".join(rng.choices([*PIECES, kind[0]], k=rng.randint(2, 10))) + kind[0] for _ in range(60)]
    opened = OPENED[kind][0]
    ends = {text: live_run._bash_close(opened + text, len(opened), kind)[0] - len(opened) for text in made}
    assert ends == {text: _real_end(kind, text) for text in made}
