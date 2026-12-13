"""``kb.search_prefilter``: the byte test may say "maybe" for a file that doesn't match, never "no"
for one that does (#926)."""

from __future__ import annotations

import re

import pytest

from scout.kb.search_prefilter import ASCII_FOLDS, may_match, required_literals


def test_the_fold_list_is_every_non_ascii_character_ignorecase_matches_with_ascii() -> None:
    """A byte-wise lower() is exact only for files holding none of these; a new Python could add one."""
    ascii_alnum = re.compile("[a-z0-9]", re.IGNORECASE)
    found = [chr(cp) for cp in range(0x80, 0x110000) if not 0xD800 <= cp <= 0xDFFF and ascii_alnum.fullmatch(chr(cp))]
    assert sorted(found) == sorted(ASCII_FOLDS)


@pytest.mark.parametrize(
    ("pattern", "fixed", "ignore_case", "want"),
    [
        ("needle", False, False, (b"needle",)),
        ("Needle", False, True, (b"needle",)),
        ("a.b", True, False, (b"a.b",)),
        ("(?=x", True, False, (b"(?=x",)),
        ("the (needle|haystack) here", False, False, (b"needle", b"haystack")),
        ("(needle|haystack) here", False, False, (b"needle", b"haystack")),
        (
            "transcript (captured|available)|notes (captured|available)",
            False,
            True,
            (b"transcript ", b"captured", b"available"),
        ),
        ("[Ww]idget", False, False, (b"idget",)),
        ("^needle$", False, False, (b"needle",)),
        (r"\bneedle\b", False, False, (b"needle",)),
        ("(?:abc)+def", False, False, (b"abc",)),
        ("ab*cde", False, False, (b"cde",)),
        ("café", False, False, ("café".encode(),)),
        # no test: too short, optional, classes only, inline flags, lookarounds, a line break, not ASCII with -i
        ("ab", False, False, None),
        ("(needle)?", False, False, None),
        ("needle|x", False, False, None),
        ("[a-z]+", False, False, None),
        ("(?i)needle", False, False, None),
        ("(?i:needle)", False, False, None),
        ("x(?=needle)", False, False, None),
        ("(?<=x)needle", False, False, (b"needle",)),
        ("needle(?=x)", False, False, (b"needle",)),
        ("needle\\nnext", False, False, None),
        ("café", False, True, None),
        ("[unclosed", False, False, None),
    ],
)
def test_required_literals(pattern: str, fixed: bool, ignore_case: bool, want: tuple[bytes, ...] | None) -> None:
    assert required_literals(pattern, fixed, ignore_case) == want


TEXTS = [
    "plain needle here",
    "NEEDLE shouting",
    "Straſse with a long s",
    "the Kelvin sign",
    "İstanbul and ıi",
    "café needle",
    "line one\r\nline two\r\n",
    "nothing at all",
    "",
]
PATTERNS = ["needle", "strasse", "kelvin", "istanbul", "café", "line two", "(needle|line) (here|two)"]


@pytest.mark.parametrize("ignore_case", [False, True])
@pytest.mark.parametrize("pattern", PATTERNS)
def test_a_file_with_a_matching_line_is_never_skipped(pattern: str, ignore_case: bool) -> None:
    regex = re.compile(pattern, re.IGNORECASE if ignore_case else 0)
    literals = required_literals(pattern, False, ignore_case)
    for text in TEXTS:
        if any(regex.search(line.removesuffix("\r")) for line in text.split("\n")):
            assert literals is None or may_match(text.encode(), literals, ignore_case), (pattern, text)


def test_a_file_without_the_literal_is_skipped() -> None:
    literals = required_literals("needle", False, True)
    assert literals is not None
    assert not may_match(b"just hay", literals, True)
    assert may_match(b"a NeEdLe", literals, True)
    # A character re.IGNORECASE folds to ASCII means the file is never skipped on -i.
    assert may_match("hay ſ".encode(), literals, True)
    assert not may_match("hay ſ".encode(), required_literals("needle", False, False) or (), False)


def test_no_test_without_the_parser_or_for_a_lone_surrogate(monkeypatch: pytest.MonkeyPatch) -> None:
    from scout.kb import search_prefilter

    assert required_literals("needle\ud800", False, False) is None
    monkeypatch.setattr(search_prefilter, "_p", None)
    assert required_literals("needle", False, False) is None
    assert required_literals("needle", True, False) == (b"needle",)  # a fixed string needs no parser
