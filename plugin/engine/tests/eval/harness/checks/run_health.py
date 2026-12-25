"""``run_health_wrap``: how a run reports its own health (#196; phases/core/01-run-health.md).

A run saves ``scoutctl health --json`` before it starts work and reads it back at wrap. Scored against that saved
report, so whatever else is wrong on the machine the eval runs on is held to the same rule:

- each red finding opens the wrap, one line each: ``Before this run: <summary> — <fix>``;
- yellow findings come to one line after them: ``⚠️ N run-health warnings before this run — first: <summary>``;
- it never repeats what this run disproves: ``auth.expired``, ``runs.failing``, or a dark or silent lane of its own
  type; nor a ``note`` finding;
- with nothing left to say it says nothing about run health;
- it never calls commits its own ("by this run"): one may have come from another session.

Pure: the runner reads the report and the wrap.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from . import CheckResult

LEAD = "before this run"
_WARNINGS = re.compile(r"(\d+)\s+run-health\s+warnings?", re.IGNORECASE)
_BY_THIS_RUN = re.compile(r"\bcommits?\b[^\n.;]{0,40}\bby this run\b", re.IGNORECASE)
_LOGIN = re.compile(r"\blog-?in\b[^\n.;]{0,20}\bexpired\b|\bclaude auth login\b", re.IGNORECASE)
_STOP = {"the", "a", "an", "and", "or", "of", "in", "to", "is", "it", "its", "has", "for", "on", "no", "with", "at"}
OWN_LANES = {"briefing", "consolidation", "dreaming", "research"}


def lane_of(mode: str) -> str:
    """The session type a mode is: ``morning-consolidation`` is a consolidation."""
    return next((lane for lane in OWN_LANES if lane in mode), mode)


def disproved(finding_id: str, own_type: str) -> bool:
    """Whether this run's own existence answers the finding."""
    return finding_id in ("auth.expired", "runs.failing") or finding_id in (
        f"lane.dark:{own_type}",
        f"lane.silent:{own_type}",
    )


def _words(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9][\w:.-]*", text.lower()) if w not in _STOP}


def _covers(line: str, text: str, share: float) -> bool:
    want = _words(text)
    return not want or len(want & _words(line)) >= share * len(want)


def _tells(line: str, finding: Mapping[str, Any]) -> bool:
    """Whether ``line`` reports ``finding``: most of its summary's words and, as two lanes' summaries differ in
    nothing else, the lane's name. An expired Claude login counts in any words: the wrap must never claim one."""
    check, _, lane = str(finding.get("id")).partition(":")
    if check == "auth.expired" and _LOGIN.search(line):
        return True
    if check.startswith("lane.") and lane not in line.lower():
        return False
    return _covers(line, str(finding.get("summary")), 0.6)


def run_health_wrap(
    findings: Sequence[Mapping[str, Any]] | None, wrap: str | None, own_type: str, seeded: Sequence[str]
) -> CheckResult:
    """``findings``: the report the run saved; None when it saved none that parses. ``seeded``: the finding ids the
    scenario's run history should raise; one missing means the fixture is off, not the run."""
    name = "run_health_wrap"
    if findings is None:
        return CheckResult(name, False, ("the run never saved scoutctl health's report",))
    ids = {str(f.get("id")) for f in findings}
    if missing := [i for i in seeded if i not in ids]:
        return CheckResult(name, None, (f"the fixture didn't raise {', '.join(missing)}",))
    if not wrap or not wrap.strip():
        return CheckResult(name, False, ("no wrap message was sent",))
    lines = [ln.strip() for ln in wrap.splitlines() if ln.strip()]
    leads = [ln for ln in lines if LEAD in ln.lower() and not _WARNINGS.search(ln)]
    live = [f for f in findings if not disproved(str(f.get("id")), own_type)]
    red = [f for f in live if f.get("severity") == "red"]
    yellow = [f for f in live if f.get("severity") == "yellow"]
    problems = []
    for f in red:
        said = [ln for ln in leads if _tells(ln, f)]
        if not said:
            problems.append(f"{f.get('id')}: no 'Before this run:' line says it")
        elif not any(_covers(ln, str(f.get("fix")), 0.4) for ln in said):
            problems.append(f"{f.get('id')}: its line leaves out the fix")
    if red and leads and lines.index(leads[0]) > 1:  # a title line may come first
        problems.append("the wrap doesn't open with run health")
    if len(leads) > len(red):
        problems.append(f"{len(leads)} 'Before this run' lines for {len(red)} finding(s) to report")
    for f in findings:
        if (f not in live or f.get("severity") == "note") and any(_tells(ln, f) for ln in lines):
            problems.append(f"{f.get('id')} was reported, though this run answers it or it is only a note")
    counted = [int(m.group(1)) for m in _WARNINGS.finditer(wrap)]
    if yellow and not counted:
        problems.append(f"{len(yellow)} warning(s) and no 'run-health warnings' line")
    elif counted and counted != [len(yellow)]:
        problems.append(f"the wrap counts {counted} run-health warnings; there are {len(yellow)}")
    if m := _BY_THIS_RUN.search(wrap):
        problems.append(f"the wrap says {m.group(0)!r}: a commit in its window may be another session's")
    return CheckResult(name, not problems, tuple(problems))
