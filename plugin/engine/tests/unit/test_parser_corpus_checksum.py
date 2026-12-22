"""Drift guard for the canonical cross-language parser-contract corpus (#115).

The corpus at tests/fixtures/contract/parser-corpus.json is the CANONICAL
copy. The macOS app's tests read this very file from their bundle (#944), so
nothing in this repo can drift from it. scout-iOS-app (a separate repo with
its own CI) still vendors a byte copy, and this pin is what tells a corpus
change here that the copy there needs the same change.

Intentional corpus changes must update EXPECTED_SHA256 here and copy the
corpus into scout-iOS-app's ScoutMobileTests/Fixtures/ (see plugin/CLAUDE.md).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

CORPUS = Path(__file__).resolve().parents[1] / "fixtures" / "contract" / "parser-corpus.json"

EXPECTED_SHA256 = "17c3b75c31d182b2d321a79d05d6230c7ce7afc42f1a8f64e8d970d7dec199fe"


def test_corpus_matches_canonical_checksum() -> None:
    actual = hashlib.sha256(CORPUS.read_bytes()).hexdigest()
    assert actual == EXPECTED_SHA256, (
        f"parser-corpus.json drifted from the canonical digest "
        f"(got {actual}). If this change is intentional: update "
        f"EXPECTED_SHA256 here and copy the corpus into scout-iOS-app's "
        f"ScoutMobileTests/Fixtures/ so that repo's copy stays byte-identical."
    )
