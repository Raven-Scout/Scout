"""Vault eval settings, with the plan's suggested default for every open decision.

Each open decision in the plan that changes what the code does is a field here, so the
owner can change it in one YAML file without touching code. The defaults are the plan's
recommendations:

- D1 ``sources_definition``: ``raw`` means raw connector originals are the sources, and
  Scout's own write-ups in ``knowledge-base/sources/`` count as notes. ``raw+kb-sources``
  also mounts those write-ups in the sources-only arm.
- D2 ``window_start`` / ``window_end`` / ``cut_points``: Oct 1 to Dec 8, cut at Nov 1,
  Nov 20 and Dec 8.
- D4 ``models`` / ``judge_model``: aliases until the freeze, which requires exact IDs.
- D5 ``audit``: a stratified sample of 60 items plus every flagged one; a set with more
  than 15% wrong in the sample is redrafted; the judge must agree with the owner's labels
  90% of the time.
- D6 ``question_scope_exclude``: ``knowledge-base/personal/**`` is left out of question
  writing.
- D7 ``slack``: channels the owner is in plus the self-DM; other direct messages are off.
- D8 ``budget_usd`` / ``spend_cap_usd``: $0.35 per session, and the runner stops before a
  plan whose ceiling passes $1,040.
- D9 ``thresholds``: a 5-point headline margin and a 3-point equivalence band.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

SOURCES_DEFINITIONS = ("raw", "raw+kb-sources")
RAW_SOURCES = ("granola", "slack", "gmail", "linear", "github")
SLACK_CHANNEL_TYPES = ("public", "private", "self_dm", "dm", "group_dm")


@dataclasses.dataclass(frozen=True)
class SlackScope:
    """D7: which Slack conversations the raw export keeps."""

    channels_member_only: bool = True
    include_self_dm: bool = True
    include_dms: bool = False
    include_group_dms: bool = False

    def allows(self, channel_type: str, *, is_member: bool = True) -> bool:
        if channel_type in ("public", "private"):
            return is_member or not self.channels_member_only
        if channel_type == "self_dm":
            return self.include_self_dm
        if channel_type == "dm":
            return self.include_dms
        if channel_type == "group_dm":
            return self.include_group_dms
        return False


@dataclasses.dataclass(frozen=True)
class AuditSettings:
    """D5: how gold answers are checked before a run."""

    sample_size: int = 60
    max_wrong_share: float = 0.15
    judge_min_agreement: float = 0.90
    seed: int = 20261209


@dataclasses.dataclass(frozen=True)
class Thresholds:
    """D9: the pass and fail rules, in percentage points and ratios, frozen before the run."""

    headline_gain_pts: float = 5.0
    equivalence_pts: float = 3.0
    no_gain_pts: float = 2.0
    cheap_token_ratio: float = 0.7
    graph_gain_pts: float = 5.0
    graph_token_ratio: float = 1.2
    graph_use_min: float = 0.20
    stale_rate_max: float = 0.05
    small_model_gain_ratio: float = 2.0
    wrong_citation_max: float = 0.02


@dataclasses.dataclass(frozen=True)
class RepeatSettings:
    """Run-to-run noise: extra passes on a fixed subset."""

    subset_size: int = 60
    extra_passes: int = 2
    seed: int = 20261209


@dataclasses.dataclass(frozen=True)
class VaultEvalConfig:
    sources_definition: str = "raw"
    raw_sources: tuple[str, ...] = RAW_SOURCES
    window_start: str = "2026-10-01"
    window_end: str = "2026-12-08"
    cut_points: tuple[str, ...] = ("2026-11-01", "2026-11-20", "2026-12-08")
    slack: SlackScope = SlackScope()
    question_scope_exclude: tuple[str, ...] = ("knowledge-base/personal/**",)
    corpus_exclude: tuple[str, ...] = ("knowledge-base/scout-mistake-audit.md",)
    models: tuple[str, ...] = ("opus", "sonnet")
    judge_model: str = "opus"
    reader: str = "autonomous"
    budget_usd: str = "0.35"
    judge_budget_usd: str = "0.10"
    timeout_s: int = 180
    spend_cap_usd: float = 1040.0
    bm25_top_k: int = 20
    audit: AuditSettings = AuditSettings()
    repeats: RepeatSettings = RepeatSettings()
    thresholds: Thresholds = Thresholds()

    def validate(self) -> None:
        if self.sources_definition not in SOURCES_DEFINITIONS:
            raise ValueError(
                f"sources_definition must be one of {SOURCES_DEFINITIONS}, got {self.sources_definition!r}"
            )
        unknown = sorted(set(self.raw_sources) - set(RAW_SOURCES))
        if unknown:
            raise ValueError(f"unknown raw sources {unknown} (known: {', '.join(RAW_SOURCES)})")
        if not self.cut_points:
            raise ValueError("cut_points needs at least one date")
        for day in (self.window_start, self.window_end, *self.cut_points):
            _check_iso_date(day)
        if sorted(self.cut_points) != list(self.cut_points):
            raise ValueError("cut_points must be in date order")
        if not (self.window_start <= self.cut_points[0] and self.cut_points[-1] <= self.window_end):
            raise ValueError("every cut point must fall inside the window")
        if not self.models:
            raise ValueError("models needs at least one model")
        if float(self.budget_usd) <= 0 or float(self.judge_budget_usd) <= 0:
            raise ValueError("budgets must be positive")
        if self.audit.sample_size < 1:
            raise ValueError("audit.sample_size must be at least 1")
        if not 0 < self.audit.judge_min_agreement <= 1:
            raise ValueError("audit.judge_min_agreement must be in (0, 1]")

    def to_dict(self) -> dict[str, Any]:
        return json.loads(json.dumps(dataclasses.asdict(self)))


def _check_iso_date(value: str) -> None:
    import datetime as dt

    try:
        dt.date.fromisoformat(value)
    except ValueError as exc:
        raise ValueError(f"{value!r} is not a YYYY-MM-DD date") from exc


_NESTED = {"slack": SlackScope, "audit": AuditSettings, "thresholds": Thresholds, "repeats": RepeatSettings}


def config_from_mapping(raw: Mapping[str, Any]) -> VaultEvalConfig:
    """Build a config from a mapping, keeping every default the mapping leaves out."""
    fields = {f.name: f for f in dataclasses.fields(VaultEvalConfig)}
    unknown = sorted(set(raw) - set(fields))
    if unknown:
        raise ValueError(f"unknown vault eval setting(s): {', '.join(unknown)}")
    kwargs: dict[str, Any] = {}
    for key, value in raw.items():
        if key in _NESTED:
            if not isinstance(value, Mapping):
                raise ValueError(f"{key} must be a mapping")
            sub = _NESTED[key]
            sub_fields = {f.name for f in dataclasses.fields(sub)}
            bad = sorted(set(value) - sub_fields)
            if bad:
                raise ValueError(f"unknown {key} setting(s): {', '.join(bad)}")
            kwargs[key] = sub(**dict(value))
        elif isinstance(value, list):
            kwargs[key] = tuple(str(v) for v in value)
        else:
            kwargs[key] = str(value) if key in ("budget_usd", "judge_budget_usd") else value
    cfg = VaultEvalConfig(**kwargs)
    cfg.validate()
    return cfg


def load_config(path: Path | None) -> VaultEvalConfig:
    """Load a YAML settings file, or the defaults when ``path`` is ``None``."""
    if path is None:
        cfg = VaultEvalConfig()
        cfg.validate()
        return cfg
    data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    if not isinstance(data, Mapping):
        raise ValueError(f"{path}: expected a YAML mapping")
    return config_from_mapping(data)


def default_config_yaml() -> str:
    """The defaults as a commented YAML file the owner can edit."""
    body = yaml.safe_dump(VaultEvalConfig().to_dict(), sort_keys=False)
    return (
        "# Scout vault eval settings. Every value here is the plan's suggested default;\n"
        "# change one before the freeze, never after. See tests/eval/harness/vault_eval/config.py.\n" + body
    )
