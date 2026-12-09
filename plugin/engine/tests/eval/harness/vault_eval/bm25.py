"""One-shot keyword retrieval for arm K: split documents into passages, rank them by BM25.

Pure: callers pass ``(path, text)`` pairs and get passages back. The arm pastes the top
passages into a single prompt with no tools, which shows whether an agent that searches
beats retrieval done once up front.
"""

from __future__ import annotations

import dataclasses
import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence

_TOKEN = re.compile(r"[a-z0-9][a-z0-9'_-]*")
_STOP = frozenset(
    "a an and are as at be by did do does for from had has have how i in is it its of on or "
    "our that the their them they this to was we were what when where which who whom why will with "
    "you your about after before".split()
)


@dataclasses.dataclass(frozen=True)
class Passage:
    path: str
    index: int
    text: str


def tokenize(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


def split_passages(path: str, text: str, *, max_words: int = 160, overlap: int = 30) -> list[Passage]:
    """Split ``text`` into overlapping word windows, keeping paragraph starts where it can."""
    words = text.split()
    if not words:
        return []
    out: list[Passage] = []
    step = max(1, max_words - overlap)
    for idx, start in enumerate(range(0, max(1, len(words) - overlap), step)):
        chunk = " ".join(words[start : start + max_words])
        if chunk:
            out.append(Passage(path=path, index=idx, text=chunk))
        if start + max_words >= len(words):
            break
    return out


def rank_bm25(
    query: str,
    passages: Sequence[Passage],
    *,
    k: int = 20,
    k1: float = 1.5,
    b: float = 0.75,
) -> list[tuple[Passage, float]]:
    """The ``k`` best passages for ``query`` by BM25, ties broken by path and order."""
    q_terms = list(dict.fromkeys(tokenize(query)))
    if not q_terms or not passages:
        return []
    docs = [Counter(tokenize(p.text)) for p in passages]
    lengths = [sum(d.values()) for d in docs]
    avg = (sum(lengths) / len(lengths)) or 1.0
    n = len(docs)
    df = {t: sum(1 for d in docs if t in d) for t in q_terms}
    scored: list[tuple[Passage, float]] = []
    for p, d, length in zip(passages, docs, lengths, strict=True):
        score = 0.0
        for t in q_terms:
            tf = d.get(t, 0)
            if not tf:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            score += idf * (tf * (k1 + 1)) / (tf + k1 * (1 - b + b * length / avg))
        if score > 0:
            scored.append((p, score))
    scored.sort(key=lambda ps: (-ps[1], ps[0].path, ps[0].index))
    return scored[:k]


def passages_for(documents: Iterable[tuple[str, str]], *, max_words: int = 160) -> list[Passage]:
    out: list[Passage] = []
    for path, text in documents:
        out.extend(split_passages(path, text, max_words=max_words))
    return out


def format_passages(ranked: Sequence[tuple[Passage, float]]) -> str:
    blocks = [f"[{i}] {p.path}\n{p.text}" for i, (p, _score) in enumerate(ranked, start=1)]
    return "\n\n".join(blocks)
