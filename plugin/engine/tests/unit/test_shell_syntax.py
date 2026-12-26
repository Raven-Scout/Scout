"""scout.kb.shell_syntax: one table of zsh's redirection operators for both gates, and a shell glob for fnmatch.

raw_read and live_run each find redirections with their own regex, built from this table. They drifted once (the
#820 review, round 10: live_run read ``>!`` as ``>`` with the target ``!``), so the parity test here spells every
operator and checks both readers take the same word as its target.
"""

from __future__ import annotations

import fnmatch
import itertools

import pytest

from scout.kb import live_run, raw_read
from scout.kb.shell_syntax import python_glob

WRITERS = [
    f"{amp}{gt}{amp2}{clobber}"
    for amp, gt, amp2, clobber in itertools.product(("", "&"), (">", ">>"), ("", "&"), ("", "|", "!"))
    if not (amp and amp2)
]  # `>`, `>>`, `>|`, `>!`, `>>|`, `>&`, `>&!`, `>>&|`, `&>`, `&>>!` …
READERS = ["<", "<>", "<&"]
OPERATORS = [*WRITERS, *READERS, "<<<"]


def test_the_table_spells_every_operator() -> None:
    assert len(WRITERS) == 18 and {">!", ">>|", ">&!", ">&|", "&>!", "&>>!", ">>&!", "&>|", "&>>"} <= set(WRITERS)


@pytest.mark.parametrize("op", OPERATORS)
@pytest.mark.parametrize("fd", ["", "1", "{fd}"])
@pytest.mark.parametrize("gap", ["", " "])
def test_both_gates_read_the_same_operator_and_target(op: str, fd: str, gap: str) -> None:
    """``OP x cat f`` runs cat: the word after the operator is its target, whichever gate reads it."""
    if fd and op.startswith("&"):
        return  # `1&>x` is the word `1`, a `&`, and `>x`: no one operator
    command = f"{fd}{op}{gap}x cat f"
    # raw_read: the redirection and its target are dropped from the words.
    assert raw_read._shell_words(command) == ["cat", "f"], command
    # live_run: the same, and the target is filed as a write, a read or a here-string.
    kept, writes, reads, strings = live_run._redirects(command)
    assert kept.split() == ["cat", "f"], command
    if op == "<>":  # opens its target for reading and writing: both (`sh <> <(…)` runs what it prints)
        assert writes == reads == ["x"] and strings == [], command
        return
    where = writes if ">" in op else strings if op == "<<<" else reads
    assert where == ["x"] and len(writes) + len(reads) + len(strings) == 1, command


@pytest.mark.parametrize("op", [">|", ">>|", "&>|", ">&|", ">>&|", "&>>|"])
def test_a_clobbering_redirection_is_no_pipe_to_either_gate(op: str) -> None:
    command = f"{op} x cat f; wc f"
    assert raw_read._shell_split(command)[0] == [[f"{op} x cat f"], [" wc f"]]
    assert [segment for segment, _op in live_run._segments_with_ops(command)] == [f"{op} x cat f", " wc f"]


@pytest.mark.parametrize(
    "command, pieces",
    [
        ("true |& > y cat a", 2),
        ("echo x >&| f |& cat a", 2),
        ("echo x >&| f", 1),
        ("a |& b | c", 3),
    ],
)
def test_pipe_with_stderr_is_one_operator_beside_the_clobbering_redirect(command: str, pieces: int) -> None:
    parts = [p for p in live_run._SEGMENTS.split(command) if p and p.strip()]
    assert len(parts) == pieces, parts
    assert not any(p.lstrip().startswith("&") for p in parts), parts


def test_a_real_pipe_still_splits() -> None:
    assert raw_read._shell_split("ls 2>&1 | cat")[0] == [["ls 2>&1 ", " cat"]]
    assert raw_read._shell_split("ls >&2|cat")[0] == [["ls >&2", "cat"]]
    assert [s for s, _ in live_run._segments_with_ops("ls 2>&1 | cat")] == ["ls 2>&1 ", " cat"]
    assert [s for s, _ in live_run._segments_with_ops("ls >&2|cat")] == ["ls >&2", "cat"]


@pytest.mark.parametrize(
    "command, kept, writes",
    [
        ("echo hi 2>&1 >| f", "echo hi", ["1", "f"]),
        ("a2>f", "a2", ["f"]),  # a fd only at a word's start
        ("10>f", "10", ["f"]),  # a fd is one digit: zsh runs `10` here
        ("٢>f cat", "٢ cat", ["f"]),  # an Arabic-Indic digit is a word, not a fd
        ("cat '>!' x", "cat '>!' x", []),  # a quoted operator is a word
    ],
)
def test_live_run_redirect_edges(command: str, kept: str, writes: list[str]) -> None:
    got = live_run._redirects(command)
    assert (" ".join(got[0].split()), got[1]) == (kept, writes)


def test_a_non_ascii_digit_is_no_fd_to_raw_read() -> None:
    assert raw_read._shell_words("٢>f cat x")[0] == "٢>f"  # the command word, as zsh runs it
    assert not raw_read._REDIRECT.match("٢>f") and raw_read._REDIRECT.match("2>f")


@pytest.mark.parametrize(
    "piece, targets",
    [
        ("gzip -c a > f", ["f"]),
        ("gzip -c a >! f", ["f"]),
        ("gzip -c a >>| f", ["f"]),
        ("gzip -c a >&! f", ["f"]),
        ("gzip -c a &>>! f", ["f"]),
        ("gzip -c a 1>| f", ["f"]),
        ("gzip -c a >&2", []),  # a duplicated fd is no file
        ("gzip -c a >& 2", []),  # nor with a space
        ("gzip -c a >& 1", []),
        ("gzip -c a >& -", []),
        ("gzip -c a >>& 2", []),
        ("gzip -c a >&! 2", ["2"]),  # the clobbering form writes a file called 2
        ("gzip -c a >& f", ["f"]),
        ("gzip -c a >&| f", ["f"]),
        ("gzip -c a &> f", ["f"]),
        ("gzip -c a >>&! f", ["f"]),
        ("gzip -c a 2>&1", []),
    ],
)
def test_stdout_targets_know_the_clobbering_forms(piece: str, targets: list[str]) -> None:
    assert raw_read._stdout_targets(piece) == targets


@pytest.mark.parametrize(
    "shell, python",
    [
        ("k[^x]owledge-base", "k[!x]owledge-base"),
        ("k[!x]owledge-base", "k[!x]owledge-base"),
        ("[^a][^b]", "[!a][!b]"),
        ("[a^]", "[a^]"),  # only a bracket's first character negates
        ("a^b", "a^b"),  # outside a bracket `^` is itself (EXTENDED_GLOB is off in a run)
        ("[^]]x", "[!]]x"),  # a `]` right after the negation is a member
        ("[]^]", "[]^]"),
        ("x[^", "x[^"),  # an unclosed bracket is plain characters
        ("[a[^]", "[a[^]"),  # a `[` inside a bracket opens nothing
        ("plain/path.md", "plain/path.md"),
        ("k[^]owledge", "k?owledge"),  # zsh: a negation nothing closes is any one character
        ("k[!]owledge", "k?owledge"),
        ("k[^]o/t]p", "k[!]o/t]p"),  # a later `]` closes it, in another path component too (zsh matches nothing)
        ("k[^]o/t[^]p", "k[!]o/t[^]p"),
        ("k[]owledge", "k[]owledge"),  # not negated: an error to zsh, plain to Python
        ("kno[[:alpha:]]ledge", "kno?ledge"),  # a class: any one character, which matches no less
        ("k[^[:space:]]o", "k?o"),
        ("k[[:lower:]x]o", "k?o"),
        ("k[[:alpha:]o", "k[[:alpha:]o"),  # unclosed
        ("k[[:x]o", "k[[:x]o"),  # no class: the set of `[`, `:` and `x`
    ],
)
def test_python_glob(shell: str, python: str) -> None:
    assert python_glob(shell) == python


def test_python_glob_matches_as_the_shell_does() -> None:
    assert not fnmatch.fnmatchcase("knowledge-base", "k[^x]owledge-base")  # fnmatch alone: `^` or `x`
    assert fnmatch.fnmatchcase("knowledge-base", python_glob("k[^x]owledge-base"))
    assert not fnmatch.fnmatchcase("knowledge-base", python_glob("k[^n]owledge-base"))
    assert fnmatch.fnmatchcase("a]x", python_glob("a[^b]x")) and not fnmatch.fnmatchcase("a]x", python_glob("a[^]]x"))
