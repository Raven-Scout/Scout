"""scoutctl setup asks about the usage count once, at a terminal, and no is the default (scout.telemetry)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from scout import setup_wizard as sw
from scout import telemetry
from scout.scripts.bootstrap_auto import AutoAction
from tests.unit.test_setup_wizard import Scripted, _deps, _opts
from tests.unit.test_setup_wizard_auto_update import ANSWERS

ON = ["telemetry", "on"]
OFF = ["telemetry", "off"]


def _setup(tmp_path, answers, *, may_ask=True, opts=None, **kw):
    deps, calls = _deps(tmp_path, **kw)
    p = answers if isinstance(answers, sw.HeadlessPrompter) else Scripted(answers)
    assert sw.run_setup(opts or _opts(tmp_path), p, replace(deps, may_ask_telemetry=lambda: may_ask)) == 0
    return p, calls


@pytest.mark.parametrize(("answer", "on"), [("", False), ("n", False), ("y", True)])
def test_asked_on_a_fresh_install_and_no_is_the_default(tmp_path, answer, on):
    p, calls = _setup(tmp_path, [*ANSWERS, "", answer, "n"])
    assert telemetry.QUESTION in p.said and telemetry.EXPLAIN in p.said
    assert (ON in calls) is on
    assert (OFF in calls) is not on  # stored, so the Mac app does not ask again


def test_ctrl_d_at_the_question_leaves_it_off(tmp_path):
    _p, calls = _setup(tmp_path, [*ANSWERS, ""])
    assert ON not in calls and OFF not in calls


def test_not_asked_when_already_on_or_blocked(tmp_path):
    p, calls = _setup(tmp_path, [*ANSWERS, "", "n"], may_ask=False)
    assert telemetry.QUESTION not in p.said and ON not in calls


def test_yes_never_turns_it_on(tmp_path):
    opts = _opts(tmp_path, yes=True, name="Alex", email="alex@example.com", first_run=False)
    _p, calls = _setup(tmp_path, sw.HeadlessPrompter(), opts=opts)
    assert ON not in calls


def test_an_upgrade_never_asks(tmp_path):
    p, calls = _setup(tmp_path, [], plan=AutoAction.UPGRADE, manager="install.sh")
    assert telemetry.QUESTION not in p.said and ON not in calls
