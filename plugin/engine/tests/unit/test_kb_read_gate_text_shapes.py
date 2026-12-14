"""The KB read gate on run programs that edit the day's action items and KB notes by plain text means (the
replay's shapes at b9f0c1ca, synthetic): an exception given text, a regular expression flag, a loop over a dict's
items, `sorted(…, reverse=True)` and a tuple assignment are text and paths the gate follows, so the programs are
allowed or recorded as edits, as they should be. And the guards: each new rule holds only for what it names."""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.kb.program_reads import program_reads
from scout.kb.python_text import text_checker
from tests.unit.test_kb_read_gate_scripts_and_text import _categories, _events, _run
from tests.unit.test_kb_read_gate_scripts_and_text import home as home  # noqa: PLC0414 - the fixture

DAY = "action-items/action-items-2026-11-23.md"

# A: the day file rewritten, a line naming a KB note put into it, an exit with a message
DAY_REWRITE = f"""python3 - <<'EOF'
import re
p = '{DAY}'
s = open(p).read()
LINK = '[[knowledge-base/a]]'
if '## Today' not in s:
    raise SystemExit('no Today section in ' + p)
s = re.sub(r'^- \\[ \\] \\[#PROJ-1234\\].*$', '', s, count=1, flags=re.M | re.S)
s = s.replace('## Today', '## Today\\n- [ ] [#PROJ-1234] see ' + LINK)
open(p, 'w').write(s)
print('done')
EOF"""

# B: a dict of each file's replacements, the day file and two KB notes, each read and written back
DICT_EDIT = f"""python3 - <<'EOF'
E = {{'{DAY}': [('x', 'y')], 'knowledge-base/a.md': [('x', 'y')], 'knowledge-base/b.md': [('x', 'z')]}}
for p, subs in E.items():
    s = open(p).read()
    for a, b in subs:
        s = s.replace(a, b)
    open(p, 'w').write(s)
EOF"""

# C: two notes as operands, named by a tuple assignment, blocks moved between them by the program's own function
MOVE = """python3 -I - knowledge-base/a.md knowledge-base/b.md <<'EOF'
import sys
rq, sh = sys.argv[1], sys.argv[2]
a = open(rq).read()
b = open(sh).read()
def grab(text):
    keep, moved = '', ''
    for part in sorted(text.split('### '), reverse=True):
        if part.startswith('done'):
            moved += '### ' + part
        else:
            keep += part
    return keep, moved
keep, moved = grab(a)
TITLE = '## From knowledge-base/a'
open(sh, 'w').write(b + TITLE + moved)
open(rq, 'w').write(keep)
print(len(moved))
EOF"""


def _edits(home: Path) -> list[dict]:
    return [r["payload"] for r in _events(home) if r["kind"] == "kb_read_gate.kb_edit"]


def test_a_day_file_rewrite_naming_a_note_in_its_text_is_allowed(home: Path) -> None:
    assert _run(home, DAY_REWRITE) is None
    assert _edits(home) == []


def test_a_dict_of_edits_to_the_day_file_and_notes_is_a_recorded_edit(home: Path) -> None:
    assert _run(home, DICT_EDIT) is None
    (row,) = _edits(home)
    assert (row["targets"], row["non_kb_targets"], row["unplaced_targets"]) == (2, 1, 0)


def test_moving_blocks_between_two_notes_given_as_operands_is_a_recorded_edit(home: Path) -> None:
    assert _run(home, MOVE) is None
    (row,) = _edits(home)
    assert (row["targets"], row["non_kb_targets"], row["unplaced_targets"], row["prints"]) == (2, 0, 0, 1)


# ----- the guards ------------------------------------------------------------------------------------------

L = '"knowledge-base/a.md"'


@pytest.mark.parametrize(
    ("program", "text"),
    [
        (f"raise SystemExit('x ' + {L})", True),
        (f"raise ValueError({L})", True),
        (f"import io\nSystemExit = io.open_code\nSystemExit({L})", False),  # rebound: not Python's own
        (f"from m import ValueError\nValueError({L})", False),
        (f"import re\nprint(re.sub('a', {L}, 'b', flags=re.M | re.I))", True),
        (f"import re\nre = object()\nprint(re.sub('a', {L}, 'b', flags=re.M))", False),
        (f"import io as re\nprint(re.sub('a', {L}, 'b', flags=re.M))", False),
        (f"d = {{'a': 'b'}}\nfor k, v in d.items():\n    print(v.replace('a', {L}))", True),
        (f"import os\nfor k, v in os.environ.items():\n    print(v.replace('a', {L}))", False),
        (f"for x in sorted(['a'], reverse=True):\n    print(x.replace('a', {L}))", True),
        (f"for x in sorted(['a'], key=len):\n    print(x.replace('a', {L}))", False),  # a function it calls
    ],
)
def test_the_text_rules_hold_only_for_what_they_name(program: str, text: bool) -> None:
    checker = text_checker(program)
    assert checker is not None
    assert checker.is_text(program.index("knowledge-base")) is text, program


@pytest.mark.parametrize(
    ("program", "expected"),
    [
        ("a, b = 'docs/x.md', 'knowledge-base/b.md'\nprint(open(b).read())", ["knowledge-base/b.md"]),
        ("x = 1; a, b = 'docs/x.md', 'docs/y.md'\nprint(open(a).read())", ["docs/x.md"]),
        ("a, b = 'docs/x.md', 'docs/y.md',\nprint(open(b).read())", ["docs/y.md"]),
        ("p = 'docs/a.md'\nprint(p, end='')\nprint(open(p).read())", ["docs/a.md"]),  # a keyword, not a store
    ],
)
def test_a_tuple_assignment_gives_each_name_its_value(program: str, expected: list[str]) -> None:
    found = program_reads("python3", ["-c", program])
    assert found is not None and found.literal == expected and not found.built


def test_a_tuple_assignment_it_cant_split_is_built() -> None:
    found = program_reads("python3", ["-c", "a, b = f()\nprint(open(a).read())"])
    assert found is not None and found.built


# A call through a name imported under another is judged as the call it is (`from io import open as oo`).
BUILT_NOTE = 'x = chr(107) + "nowledge-base/projects/a/a.md"; '
ALIASED = [
    "from io import open as oo; print(oo(x).read())",
    "from io import (open as oo); print(oo(x).read())",
    "from builtins import open as b; print(b(x).read())",
    "from codecs import open as c; print(c(x).read())",
    "from tokenize import open as t; print(t(x).read())",
    "from linecache import getlines as g; print(g(x))",
]


@pytest.mark.parametrize("program", ALIASED)
def test_an_aliased_opener_of_a_built_path_is_recorded(home: Path, program: str) -> None:
    command = f"python3 -c '{BUILT_NOTE}{program}'"
    assert _run(home, command) is None, command
    assert _categories(home) == [["program_path"]], command


@pytest.mark.parametrize("program", [p.replace("(x)", "('knowledge-base/a.md')") for p in ALIASED])
def test_an_aliased_opener_of_a_kb_note_is_denied(home: Path, program: str) -> None:
    assert _run(home, f'python3 -c "{program}"') is not None, program


def test_an_aliased_opener_is_judged_in_an_f_string_and_by_its_own_name_only() -> None:
    found = program_reads("python3", ["-c", "from io import open as oo\nprint(f'{oo(p).read()}')"])
    assert found is not None and found.built
    found = program_reads("python3", ["-c", "from io import BytesIO as oo\nprint(oo(b'x').read())"])
    assert found is None or not found.built
