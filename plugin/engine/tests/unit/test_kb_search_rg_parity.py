"""``kb search`` finds the same lines with ``rg`` and with the Python scan (#926).

The Python scan skips files by their bytes and finds lines from whole-file matches;
``rg`` is the reference. Every pattern here is one both engines read the same way.
Skipped where no ``rg`` binary is on PATH.

Two gaps are the dialects', not the scan's, so no pattern here exercises them: Python's
``re.IGNORECASE`` matches ``İ`` and ``ı`` with ``i`` where ``rg`` doesn't, and a byte that
isn't UTF-8 reads as U+FFFD in Python (``.`` matches it) but matches no ``.`` in ``rg``.

A third comes with ``rg --crlf`` (which makes ``$`` match before ``\\r\\n``, as the Python scan
does): around a lone ``\\r`` in the middle of a line (old Mac line endings), ``rg`` lets ``$``
match before it and won't match it with ``.``, ``[^x]`` or ``\\s``, where Python does the
reverse. :func:`test_a_lone_cr_agrees_away_from_the_cr` pins what still agrees there.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from scout.kb import read as kb_read
from scout.kb.ontology import clear_frontmatter_cache

pytestmark = pytest.mark.skipif(kb_read.find_rg() is None, reason="rg not installed")

FILES: dict[str, bytes] = {
    "knowledge-base/projects/widget.md": b"# Widget\nthe needle project\nNeedle again\n\nlast line\n",
    "knowledge-base/people/ana.md": "# Ana\nStraſse and the KELVIN sign: K\nİstanbul, ıi, café needle\n".encode(),
    "notes/crlf.md": b"first\r\nneedle line\r\nlast needle\r\n",
    "notes/no-final-newline.md": b"one\nneedle two",
    "notes/blank-lines.md": b"\n\nneedle\n\n",
    "notes/across.md": b"needle\nnext line\nneedle  spaced out\nneedle\n\nend\n",
    "notes/latin1.md": b"caf\xe9 needle\n\xff\xfe bytes\n",
    "notes/empty.md": b"",
    "notes/only-newline.md": b"\n",
    "notes/binary.bin": b"needle\x00\x01needle",
    "action-items/action-items-2026-11-01.md": b"- [ ] needle task\n- [x] other task\n",
}

PATTERNS = [
    "needle",
    "Needle",
    "^needle",
    "needle$",
    "^$",
    "^",
    r"\bneedle\b",
    "needle project|last line",
    "(needle|other) (task|line)",
    "[Nn]eedle",
    r"needle\s+\w+",
    "e[^z]+n",
    r"x*",
    "line",
    "strasse",
    "kelvin",
    "café",
    "c.f",
    r"\d",
    "task$",
]


@pytest.fixture(scope="module")
def vault(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("rg-parity")
    (root / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    for rel, data in FILES.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(data)
    return root


def _found(vault: Path, pattern: str, fixed: bool, ignore_case: bool) -> set[tuple[str, int, str]]:
    clear_frontmatter_cache()
    return {(m.path, m.line, m.text) for m in kb_read.search(vault, "owner", pattern, (), fixed, ignore_case)}


@pytest.mark.parametrize("ignore_case", [False, True], ids=["case", "ignore-case"])
@pytest.mark.parametrize("pattern", PATTERNS)
def test_rg_and_the_python_scan_find_the_same_lines(
    vault: Path, pattern: str, ignore_case: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    with_rg = _found(vault, pattern, False, ignore_case)
    monkeypatch.setattr(kb_read, "find_rg", lambda: None)
    assert _found(vault, pattern, False, ignore_case) == with_rg


@pytest.mark.parametrize("ignore_case", [False, True], ids=["case", "ignore-case"])
@pytest.mark.parametrize("pattern", ["needle", "Needle again", "(needle|", "café", "a.b", "K", "ſ"])
def test_fixed_strings_agree_too(vault: Path, pattern: str, ignore_case: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    with_rg = _found(vault, pattern, True, ignore_case)
    monkeypatch.setattr(kb_read, "find_rg", lambda: None)
    assert _found(vault, pattern, True, ignore_case) == with_rg


LONE_CR = b"needle\rnext line\nan old\rmac line\nplain needle\n"


@pytest.mark.parametrize("pattern", ["needle", "line", "^an", "mac line$", "^plain", r"\bold\b", "next"])
def test_a_lone_cr_agrees_away_from_the_cr(tmp_path: Path, pattern: str, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "scout-config.yaml").write_text("user:\n  name: Alex\n", encoding="utf-8")
    (tmp_path / "old-mac.md").write_bytes(LONE_CR)
    with_rg = _found(tmp_path, pattern, False, False)
    monkeypatch.setattr(kb_read, "find_rg", lambda: None)
    assert _found(tmp_path, pattern, False, False) == with_rg
