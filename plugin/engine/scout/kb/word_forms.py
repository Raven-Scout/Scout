"""How a search compares words in any language: which words a text has, and which spellings are the same word.

Three rules, used by ``kb search --ranked`` (:meth:`scout.kb.backend.FilesBackend.ranked_search`), by the search other
agents get (:mod:`scout.kb.agent_query`), and by the lookups of names and links:

- **Accents don't count** (:func:`fold`). ``reseni`` finds "řešení", ``елка`` finds "ёлка", ``lodz`` finds "Łódź",
  ``strasse`` finds "Straße". The marks of ガ and パ do count: カ and ガ are two letters, not one with an accent.
- **An umlaut may be spelled out** (:func:`spellings`), as people type German without one: ``mueller`` finds "Müller"
  and ``Müller`` finds "Mueller".
- **A run written without spaces is several words** (:func:`words`). A question such as 来年の顧客会議はいつですか has
  no space to split at, so it is split where the script changes. Its particles (hiragana) count only when there is
  nothing else, and a longer run of Chinese characters is taken two at a time, as search engines do without a
  dictionary.

Nothing here knows a language's grammar: ``řešení`` finds "řešením", which holds it, but not the other way round.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

# Letters Unicode has no accent-free form for.
_SPELLED = {
    "ß": "ss", "æ": "ae", "œ": "oe", "ø": "o", "ł": "l", "đ": "d", "ð": "d", "þ": "th", "ħ": "h", "ŧ": "t", "ı": "i",
    "ς": "σ",
}  # fmt: skip
_SPELLED_TABLE = str.maketrans(_SPELLED)
_UMLAUTS = {"ä": "ae", "ö": "oe", "ü": "ue"}
_UMLAUT = re.compile("[äöüÄÖÜ\u0308]")
_UMLAUT_TABLE = str.maketrans(_UMLAUTS)
_KANA_VOICING = "\u3099\u309a"

_HAN = "\u3005\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
_KATAKANA = "\u30a1-\u30fa\u30fc-\u30ff"
_HIRAGANA = "\u3041-\u3096\u309d-\u309f"
# A number with the sign after it (2026年, 3月) is one word: apart, neither says anything.
_PIECE = re.compile(rf"\d+[{_HAN}]|[{_HAN}]+|[{_KATAKANA}]+|[{_HIRAGANA}]+|[^{_HAN}{_KATAKANA}{_HIRAGANA}]+")
_JAPANESE_OR_CHINESE = re.compile(f"[{_HAN}{_KATAKANA}{_HIRAGANA}]")
_ONLY_HAN = re.compile(f"[{_HAN}]+")
_ONLY_HIRAGANA = re.compile(f"[{_HIRAGANA}]+")
# Scripts where a word of two letters is a whole name or noun: Chinese, Japanese and Korean.
_DENSE = re.compile(f"[{_HAN}{_KATAKANA}{_HIRAGANA}\uac00-\ud7af]")


@lru_cache(maxsize=1)
def _marks() -> str:
    """Every combining mark, for a character class. ``\\w`` leaves them out, which would cut a Hindi or Thai word."""
    return "".join(re.escape(chr(c)) for c in range(0x300, 0xFFFF) if unicodedata.category(chr(c)) in ("Mn", "Mc"))


@lru_cache(maxsize=1)
def _dropped() -> re.Pattern[str]:
    """The marks :func:`fold` leaves out."""
    marks = (chr(c) for c in range(0x300, 0xFFFF) if unicodedata.combining(chr(c)))
    return re.compile("[" + "".join(re.escape(m) for m in marks if m not in _KANA_VOICING) + "]+")


@lru_cache(maxsize=2)
def _word(joined: bool) -> re.Pattern[str]:
    word = rf"(?:[^\W_][{_marks()}]*)+"
    return re.compile(rf"{word}(?:[-']{word})*" if joined else word)


class _Folded(dict[int, str]):
    """What each lower-case character folds to, worked out the first time it is met: whole notes go through it."""

    def __missing__(self, code: int) -> str:
        plain = _dropped().sub("", unicodedata.normalize("NFKD", chr(code)))
        self[code] = out = unicodedata.normalize("NFC", plain).translate(_SPELLED_TABLE)
        return out


_FOLDED = _Folded()


def fold(text: str) -> str:
    """``text`` in lower case without accents."""
    low = text.lower()
    if low.isascii():
        return low
    return unicodedata.normalize("NFC", unicodedata.normalize("NFC", low).translate(_FOLDED))


def spell_umlauts(text: str) -> str:
    """:func:`fold`, with ä, ö and ü written ae, oe and ue."""
    low = text.lower()
    return low if low.isascii() else fold(unicodedata.normalize("NFC", low).translate(_UMLAUT_TABLE))


def spellings(text: str) -> tuple[str, ...]:
    """The folded forms of ``text``, one or two: a word is in it when any form of the word is in any of these."""
    plain = fold(text)
    if text.isascii() or not _UMLAUT.search(text):
        return (plain,)
    return tuple(dict.fromkeys((plain, spell_umlauts(text))))


def words(text: str, *, joined: bool = False) -> list[str]:
    """The words of ``text`` in reading order, in lower case with their accents. With ``joined``, words joined by a
    hyphen or an apostrophe are one."""
    low = unicodedata.normalize("NFC", text.lower())
    return [piece for word in _word(joined).findall(low) for piece in split_unspaced(word)]


def folded_words(text: str) -> list[str]:
    """The words of ``text`` as :func:`fold` writes them; a run without spaces stays whole."""
    return _word(False).findall(fold(text))


def search_words(text: str, *, joined: bool = False) -> list[str]:
    """:func:`words`, less the ones that say too little to search by: single letters, and Japanese particles between
    other words. All of them when nothing else is left."""
    found = words(text, joined=joined)
    long = [w for w in found if len(w) >= 2]
    kept = [w for w in long if not _ONLY_HIRAGANA.fullmatch(w)]
    return kept or long or found


def split_unspaced(word: str) -> list[str]:
    """``word`` cut into words when it is Japanese or Chinese, which has no spaces to do it."""
    if not _JAPANESE_OR_CHINESE.search(word):
        return [word]
    out: list[str] = []
    for piece in _PIECE.findall(unicodedata.normalize("NFKC", word)):
        if len(piece) > 2 and _ONLY_HAN.fullmatch(piece):
            out += [piece[i : i + 2] for i in range(len(piece) - 1)]
        else:
            out.append(piece)
    return out


def is_dense(text: str) -> bool:
    """Whether ``text`` is in a script where two letters make a whole word (Chinese, Japanese, Korean)."""
    return _DENSE.search(text) is not None


@lru_cache(maxsize=1)
def _written_as() -> dict[str, tuple[str, ...]]:
    """Each folded letter or pair of letters, and what else it may be written as."""
    out: dict[str, list[str]] = {}
    for start, end in ((0xAA, 0x250), (0x370, 0x530), (0x5D0, 0x700), (0x1E00, 0x2000), (0xFF10, 0xFFA0)):
        for code in range(start, end):
            c = chr(code)
            folded = fold(c)
            if folded != c.lower() and folded.isalnum():
                out.setdefault(folded, []).append(c)
    for umlaut, spelled in _UMLAUTS.items():
        forms = (umlaut, umlaut.upper())
        out.setdefault(spelled, []).extend([*forms, *(unicodedata.normalize("NFD", f) for f in forms)])
    for code in range(0xFF66, 0xFF9E):  # half-width katakana, whose voicing is a character of its own
        for voicing in ("\uff9e", "\uff9f"):
            pair = chr(code) + voicing
            folded = fold(pair)
            if len(folded) == 1:
                out.setdefault(folded, []).append(pair)
    return {k: tuple(dict.fromkeys(v)) for k, v in out.items()}


def pattern(word: str) -> str:
    """A regular expression, for a search that ignores case, that finds ``word`` in text as it was written: with or
    without accents, composed or not. ``rg`` and Python read it the same way."""
    return "(?:" + "|".join(_pattern(form) for form in spellings(word)) + ")"


def _pattern(folded: str) -> str:
    known = _written_as()
    out: list[str] = []
    i = 0
    while i < len(folded):
        pair = folded[i : i + 2]
        if len(pair) == 2 and pair in known:
            out.append(f"(?:{_letter(pair[0])}{_letter(pair[1])}|{_any_of(known[pair])}{_ACCENTS})")
            i += 2
        else:
            out.append(_letter(folded[i]))
            i += 1
    return "".join(out)


_ACCENTS = "[\u0300-\u036f]*"


@lru_cache(maxsize=4096)
def _letter(c: str) -> str:
    """One folded letter in every way it may be written, with any marks :func:`fold` drops after it."""
    if c.isascii() and not c.isalpha():
        return re.escape(c)
    apart = unicodedata.normalize("NFD", c)
    forms = (c, *([apart] if apart != c else []), *_written_as().get(c, ()))
    if ord(c) < 0x530:
        return _any_of(forms) + _ACCENTS
    block = ord(c) & ~0x7F  # a script's own marks are in its block
    own = "".join(m for m in map(chr, range(block, block + 0x80)) if _dropped().match(m))
    return _any_of(forms) + (f"[{own}]*" if own else "")


def _any_of(forms: tuple[str, ...]) -> str:
    single = "".join(f for f in forms if len(f) == 1)
    longer = [re.escape(f) for f in forms if len(f) > 1]
    one = [re.escape(single) if len(single) == 1 else f"[{single}]"] if single else []
    return one[0] if one and not longer else "(?:" + "|".join([*longer, *one]) + ")"
