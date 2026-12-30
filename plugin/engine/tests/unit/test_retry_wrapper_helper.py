"""tests._retry_wrapper: a template placeholder a test forgot to fill in fails the test (#937)."""

from __future__ import annotations

import pytest

from tests._retry_wrapper import fill


def test_every_placeholder_is_filled_in() -> None:
    assert fill('V="${X:-{{SCOUT_DIR}}}"', {"SCOUT_DIR": "/v"}) == 'V="${X:-/v}"'


def test_a_placeholder_left_over_fails_the_test() -> None:
    with pytest.raises(AssertionError, match=r"\{\{SCOUT_DIR\}\}"):
        fill("{{INSTANCE_NAME}} {{SCOUT_DIR}}", {"INSTANCE_NAME": "Scout"})
