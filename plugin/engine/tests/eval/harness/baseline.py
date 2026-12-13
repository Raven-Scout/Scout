"""Release baselines: one recorded summary per minor release, kept for comparison (#945).

``eval.sh compare`` scores the working tree against a base ref, and its cache is one maintainer's, keyed by content:
it answers "did this change regress?", never "how does this release behave next to the last one?". A baseline is the
second: ``eval.sh baseline record`` runs the scenarios on the release branch and writes a small summary to
``tests/eval/baselines/v<MAJOR>.<MINOR>.json``, which the release PR commits. A release's file is never overwritten
(``--replace`` is for re-recording the same release), so the previous release's baseline stays next to it, and
``eval.sh baseline compare`` reports the difference between two of them.

A summary holds counts and numbers, never a transcript, a path or a vault's text: what each check scored per
scenario (passed, failed, could not evaluate), each metric's value per scored sample, and which model, CLI and commit
recorded it. The scenarios are synthetic, so nothing in it is private.

The comparison uses ``eval.sh compare``'s verdict rules (``verdicts.py``): a check stable on the old baseline that
misses at least twice on the new one is a regression; one miss is ``flaky on head``; fewer than 2 evaluable samples
is ``need N≥2``. A metric is worse when the new median is above the old maximum. Unlike ``compare``, a different model
or CLI doesn't block the verdict (successive releases rarely share a CLI version): the report names the difference,
since it may explain a change as well as the release can.
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from statistics import median
from typing import Any

from .build import EVAL_ROOT
from .report import METRICS
from .runner import SampleResult
from .verdicts import LIMITS_ROW, _verdict, hit_limit

BASELINES_DIR = EVAL_ROOT / "baselines"
SCHEMA_VERSION = 1
_RELEASE = re.compile(r"^v?(\d+)\.(\d+)(?:\.\d+(?:[-+][0-9A-Za-z.-]+)?)?$")


def release_label(version: str) -> str:
    """``0.18.32`` (or ``v0.19``, ``0.19.0-rc.1``) → ``v0.18``: baselines are per minor release."""
    m = _RELEASE.match(version.strip())
    if not m:
        raise ValueError(f"release {version!r} is not MAJOR.MINOR or MAJOR.MINOR.PATCH")
    return f"v{int(m.group(1))}.{int(m.group(2))}"


def _order(label: str) -> tuple[int, int]:
    m = _RELEASE.match(label)
    return (int(m.group(1)), int(m.group(2))) if m else (-1, -1)


def baseline_path(label: str, root: Path = BASELINES_DIR) -> Path:
    return root / f"{release_label(label)}.json"


def list_baselines(root: Path = BASELINES_DIR) -> list[Path]:
    """Recorded baselines, oldest release first."""
    found = [p for p in root.glob("v*.json") if _RELEASE.match(p.stem)] if root.is_dir() else []
    return sorted(found, key=lambda p: _order(p.stem))


def _scenario_summary(samples: Sequence[SampleResult], mode: str) -> dict[str, Any]:
    scored = [s for s in samples if not s.aborted]
    checks: dict[str, dict[str, int]] = {}
    for s in scored:
        for c in s.checks:
            row = checks.setdefault(c.name, {"passed": 0, "failed": 0, "unknown": 0})
            row["passed" if c.passed is True else "failed" if c.passed is False else "unknown"] += 1
    metrics: dict[str, list[float]] = {}
    for label, get in METRICS:
        values = [v for s in scored if s.metrics is not None and (v := get(s, s.metrics)) is not None]
        if values:
            metrics[label] = [float(v) for v in values]
    return {
        "mode": mode,
        "samples": len(samples),
        "scored": len(scored),
        "limit_hits": sum(1 for s in samples if hit_limit(s)),
        "aborted": dict(Counter(str(s.aborted.get("reason")) for s in samples if s.aborted and not hit_limit(s))),
        "checks": checks,
        "metrics": metrics,
    }


def summarize(
    samples: Sequence[SampleResult],
    *,
    release: str,
    engine_version: str,
    model: str,
    cli_version: str,
    checkout: Mapping[str, Any],
    modes: Mapping[str, str],
    now: datetime | None = None,
) -> dict[str, Any]:
    """The baseline document for ``samples``. ``modes``: scenario name → its mode."""
    by_scenario: dict[str, list[SampleResult]] = {}
    for s in samples:
        by_scenario.setdefault(s.scenario, []).append(s)
    resolved = sorted({str(s.meta.get("resolved_model")) for s in samples if s.meta.get("resolved_model")})
    return {
        "schema_version": SCHEMA_VERSION,
        "release": release_label(release),
        "engine_version": engine_version,
        "recorded_at": (now or datetime.now(UTC)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "model": model,
        "resolved_models": resolved,
        "cli_version": cli_version,
        "commit": checkout.get("commit"),
        "dirty": checkout.get("dirty"),
        "scenarios": {
            name: _scenario_summary(group, modes.get(name, "")) for name, group in sorted(by_scenario.items())
        },
    }


def write_baseline(doc: Mapping[str, Any], path: Path, *, replace: bool = False) -> Path:
    """Write ``doc``; a release's existing baseline is refused unless ``replace``."""
    if path.exists() and not replace:
        raise FileExistsError(f"{path.name} already exists: pass --replace to record {doc['release']} again")
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}-", suffix=".json.tmp")
    try:  # an interrupted write leaves the old baseline whole, never a truncated one
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return path


def earlier_baselines(label: str, root: Path = BASELINES_DIR) -> list[Path]:
    """The recorded baselines of releases before ``label``'s minor release, oldest first."""
    mine = _order(release_label(label))
    return [p for p in list_baselines(root) if _order(p.stem) < mine]


def load_baseline(path: Path) -> dict[str, Any]:
    doc = json.loads(path.read_text(encoding="utf-8"))
    if (
        not isinstance(doc, dict)
        or doc.get("schema_version") != SCHEMA_VERSION
        or not isinstance(doc.get("scenarios"), dict)
    ):
        raise ValueError(f"{path.name} is not a schema-{SCHEMA_VERSION} eval baseline")
    return doc


@dataclass(frozen=True)
class Row:
    name: str
    old: tuple[int, int]  # passed, evaluable
    new: tuple[int, int]
    verdict: str


@dataclass(frozen=True)
class MetricChange:
    label: str
    old: tuple[float, float, float]  # median, min, max
    new: tuple[float, float, float]
    worse: bool


@dataclass
class ScenarioComparison:
    name: str
    checks: list[Row] = field(default_factory=list)
    metrics: list[MetricChange] = field(default_factory=list)


@dataclass
class BaselineComparison:
    old: str
    new: str
    scenarios: list[ScenarioComparison]
    only_old: list[str]
    only_new: list[str]
    notes: list[str]

    @property
    def regressions(self) -> list[str]:
        return [f"{s.name}: {r.name}" for s in self.scenarios for r in s.checks if r.verdict.startswith("regression")]


def _spread(values: Sequence[float]) -> tuple[float, float, float]:
    return (median(values), min(values), max(values))


def _compare_scenario(name: str, old: Mapping[str, Any], new: Mapping[str, Any]) -> ScenarioComparison:
    out = ScenarioComparison(name)
    o_checks, n_checks = old.get("checks", {}), new.get("checks", {})
    for check in dict.fromkeys([*o_checks, *n_checks]):
        o, n = o_checks.get(check, {}), n_checks.get(check, {})
        op, on = o.get("passed", 0), o.get("passed", 0) + o.get("failed", 0)
        np_, nn = n.get("passed", 0), n.get("passed", 0) + n.get("failed", 0)
        if not o:
            verdict = "new check"
        elif not n:
            verdict = "dropped check"
        elif n.get("unknown", 0) > o.get("unknown", 0):
            verdict = "regression (new not evaluated)"
        else:
            verdict = _verdict(op, on, np_, nn)
        out.checks.append(Row(check, (op, on), (np_, nn), verdict))
    o_n, n_n = old.get("samples", 0), new.get("samples", 0)
    if old.get("limit_hits") or new.get("limit_hits"):
        o_in, n_in = o_n - old.get("limit_hits", 0), n_n - new.get("limit_hits", 0)
        out.checks.append(Row(LIMITS_ROW, (o_in, o_n), (n_in, n_n), _verdict(o_in, o_n, n_in, n_n)))
    o_metrics, n_metrics = old.get("metrics", {}), new.get("metrics", {})
    for label, _get in METRICS:
        ov, nv = o_metrics.get(label) or [], n_metrics.get(label) or []
        if ov and nv:
            worse = len(ov) >= 2 and len(nv) >= 2 and median(nv) > max(ov)
            out.metrics.append(MetricChange(label, _spread(ov), _spread(nv), worse))
    return out


def compare_baselines(old: Mapping[str, Any], new: Mapping[str, Any]) -> BaselineComparison:
    o_s, n_s = old["scenarios"], new["scenarios"]
    notes = []
    for key, what in (("resolved_models", "models"), ("cli_version", "Claude Code CLI")):
        if old.get(key) != new.get(key):
            notes.append(
                f"different {what}: {old.get(key)} → {new.get(key)}; a change may come from it, not the release"
            )
    for doc in (old, new):
        if doc.get("dirty"):
            notes.append(f"{doc['release']} was recorded from a tree with uncommitted changes")
        aborted = {n: s["aborted"] for n, s in doc["scenarios"].items() if s.get("aborted")}
        if aborted:
            notes.append(f"{doc['release']} had aborted samples (left out): {aborted}")
    return BaselineComparison(
        old=str(old["release"]),
        new=str(new["release"]),
        scenarios=[_compare_scenario(n, o_s[n], n_s[n]) for n in sorted(set(o_s) & set(n_s))],
        only_old=sorted(set(o_s) - set(n_s)),
        only_new=sorted(set(n_s) - set(o_s)),
        notes=notes,
    )


def _fmt(value: float) -> str:
    return f"{value:g}" if value == int(value) else f"{value:.2f}"


def format_baseline_comparison(cmp: BaselineComparison) -> str:
    a, b = cmp.old, cmp.new
    lines = [f"== eval baselines: {b} vs {a} =="]
    lines += [f"note: {n}" for n in cmp.notes]
    for s in cmp.scenarios:
        lines += ["", f"-- {s.name} --", f"{'check':<24}{a:>8}{b:>8}  verdict"]
        for r in s.checks:
            lines.append(f"{r.name:<24}{f'{r.old[0]}/{r.old[1]}':>8}{f'{r.new[0]}/{r.new[1]}':>8}  {r.verdict}")
        if s.metrics:
            lines.append(f"{'metric (median [min–max])':<36}{a:>26}{b:>26}")
        for m in s.metrics:
            old = f"{_fmt(m.old[0])} [{_fmt(m.old[1])}–{_fmt(m.old[2])}]"
            new = f"{_fmt(m.new[0])} [{_fmt(m.new[1])}–{_fmt(m.new[2])}]"
            lines.append(f"{m.label:<36}{old:>26}{new:>26}{'  WORSE' if m.worse else ''}")
    if cmp.only_new:
        lines += ["", f"only in {b} (no earlier baseline): {', '.join(cmp.only_new)}"]
    if cmp.only_old:
        lines += ["", f"only in {a} (not recorded for {b}): {', '.join(cmp.only_old)}"]
    if cmp.regressions:
        lines += ["", f"REGRESSION: {'; '.join(cmp.regressions)}"]
    return "\n".join(lines)


def format_list(paths: Sequence[Path]) -> str:
    if not paths:
        return "no eval baselines recorded yet (eval.sh baseline record)"
    lines = []
    for p in paths:
        try:
            doc = load_baseline(p)
        except (OSError, ValueError) as exc:
            lines.append(f"{p.stem}  unreadable: {exc}")
            continue
        sessions = sum(s.get("samples", 0) for s in doc["scenarios"].values())
        lines.append(
            f"{doc['release']}  recorded {doc.get('recorded_at')}  engine {doc.get('engine_version')}  "
            f"{len(doc['scenarios'])} scenarios, {sessions} samples on {doc.get('model')}  "
            f"commit {str(doc.get('commit'))[:12]}"
        )
    return "\n".join(lines)
