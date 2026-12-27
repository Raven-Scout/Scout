"""Run health counts the calls the gate refused in scheduled runs, by fixed kind (#618): never the recorded form, which
can hold a word of the command or a folder's name, and never a push."""

from __future__ import annotations

import inspect
import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from scout import health, health_notify
from scout.hooks import kb_read_gate
from scout.kb import hook_paths, live_run, refusal_kinds
from scout.kb.file_runners import RUNS_FILES

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
AT = NOW - timedelta(hours=3)


def _event(at: datetime, payload: object, *, kind: str = health.REFUSED_EVENT) -> str:
    ts = at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return json.dumps({"id": "x", "ts": ts, "kind": kind, "source": "hook:kb-read-gate", "payload": payload})


def _vault(tmp_path: Path, events: list[tuple[datetime, str]]) -> Path:
    logs = tmp_path / "Scout" / ".scout-logs"
    logs.mkdir(parents=True)
    for at, line in events:
        with (logs / f"schedule-events-{at.date().isoformat()}.jsonl").open("a") as fh:
            fh.write(line + "\n")
    return logs.parent


def _refused(*forms: object, at: datetime = AT) -> list[tuple[datetime, str]]:
    return [(at, _event(at, {"form": form, "mode": "research"})) for form in forms]


def _finding(vault: Path) -> health.Finding | None:
    report = health.evaluate(vault, now=NOW)
    return next((f for f in report.findings if f.id == "runs.refused_calls"), None)


def test_no_line_without_a_refused_call(tmp_path: Path) -> None:
    other = _event(AT, {"form": "--no-verify"}, kind="kb_read_gate.unresolved_read")
    junk = "not json kb_read_gate.hook_skip"
    old = NOW - health.REFUSED_WINDOW - timedelta(hours=1)
    events = [(AT, other), (AT, junk), *_refused("--no-verify", at=old)]
    assert _finding(_vault(tmp_path, events)) is None


def test_one_line_counts_each_kind_in_a_fixed_order(tmp_path: Path) -> None:
    earlier = AT - timedelta(days=2)
    events = _refused(hook_paths.SECRETS, "-c core.hooksPath", at=earlier) + _refused("--no-verify", ".git/hooks")
    found = _finding(_vault(tmp_path, events))
    assert found is not None
    assert (found.severity, found.group, found.action, found.source) == ("note", "guarded", None, "events")
    assert found.since == AT  # the newest
    assert found.summary == (
        "Scout's gate refused 4 calls by scheduled runs in the last 7 days, by what they would have touched or used: "
        "commit hooks 3, secrets and sign-ins 1."
    )
    assert found.fix.startswith("Nothing to fix")


def test_a_recorded_form_or_folder_name_is_never_shown(tmp_path: Path) -> None:
    forms = [
        f"{hook_paths.UNPACKED} (/Users/alex/private-folder)",
        f"{live_run.GIT_FORM} (git private-word)",
        "-c private.key",
        "git config private.key",
        "private-form nothing knows",
        {"private": "shape"},
        None,
    ]
    events = [*_refused(*forms), (AT, _event(AT, "private payload"))]
    found = _finding(_vault(tmp_path, events))
    assert found is not None
    assert "private" not in found.summary + found.fix + json.dumps(found.action)
    assert found.summary.endswith(": git settings 2, other git commands 1, commands the gate can't check 1, other 4.")


def test_it_never_sends_a_push(tmp_path: Path) -> None:
    found = _finding(_vault(tmp_path, _refused(*["--no-verify"] * 50)))
    assert found is not None
    pushes, _ = health_notify.plan(health.build_report([found], now=NOW, last_ok_at=None), {}, now=NOW)
    assert pushes == []


def test_what_the_gate_records_is_what_is_counted(tmp_path: Path) -> None:
    vault = _vault(tmp_path, [])
    kb_read_gate._record_hook_skip(vault, "-c core.hooksPath", "research")
    kb_read_gate.flush_audit()
    (found,) = health.refused_call_findings(vault=vault, now=datetime.now(UTC))
    assert "refused 1 call by" in found.summary and "commit hooks 1." in found.summary


@pytest.mark.parametrize(
    ("form", "kind"),
    [
        ("--no-verify", refusal_kinds.COMMIT_HOOKS),
        ("-n", refusal_kinds.COMMIT_HOOKS),
        ("commit-tree", refusal_kinds.COMMIT_HOOKS),
        ("git config core.hooksPath", refusal_kinds.COMMIT_HOOKS),
        ("--config-env core.hooksPath", refusal_kinds.COMMIT_HOOKS),
        ("git clone --template", refusal_kinds.COMMIT_HOOKS),
        ("git config --global", refusal_kinds.GIT_SETTINGS),
        ("-c <unknown>", refusal_kinds.GIT_SETTINGS),
        ("GIT_CONFIG_*", refusal_kinds.GIT_SETTINGS),
        (f"{live_run.GIT_FORM} (git push)", refusal_kinds.GIT_COMMANDS),
        ("git ext:: URL", refusal_kinds.GIT_COMMANDS),
        ("GIT_SSH", refusal_kinds.GIT_COMMANDS),
        (f"{live_run.COMMAND_WORD_FORM} (loop_variable)", refusal_kinds.UNCHECKED),
        (f"{live_run.SHIELD_CHARS}: U+E000", refusal_kinds.UNCHECKED),
        (f"{RUNS_FILES} (more values than are checked)", refusal_kinds.UNCHECKED),
        ("", refusal_kinds.OTHER),
        (7, refusal_kinds.OTHER),
    ],
)
def test_kinds(form: object, kind: str) -> None:
    assert refusal_kinds.kind_of(form) == kind


def test_every_form_the_gate_has_its_own_words_for_has_a_kind() -> None:
    """A form added to the gate's deny texts gets a kind here too, not "other"."""
    names = set(re.findall(r"\bhp\.([A-Z_]+)", inspect.getsource(kb_read_gate._deny_skip_form)))
    assert len(names) > 25
    unknown = {n for n in names if refusal_kinds.kind_of(getattr(hook_paths, n)) == refusal_kinds.OTHER}
    assert unknown == set()
