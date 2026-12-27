"""tests/conftest.py keeps the collected suite out of the garbage collector's way (#921)."""

from __future__ import annotations

import gc

import pytest


def test_a_collection_does_not_walk_the_collected_suite(request: pytest.FixtureRequest) -> None:
    """A full collection walked every collected test, 0.4 s of CPU time for the whole suite, inside whichever test
    set it off: enough on a loaded macOS runner to use up the gate's 1 s for matching a glob."""
    assert gc.get_freeze_count() > 0
    walked = {id(obj) for obj in gc.get_objects()}
    assert not [item.nodeid for item in request.session.items if id(item) in walked]
