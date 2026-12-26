"""Read/write support for the vault's canonical ``budget:`` block.

Split from :mod:`scout.scripts.budget_check` on purpose. That module sits on the
pre-run gate path and stays minimal — one regex scanner, no pyyaml (#74).
Everything here serves interactive callers instead: ``scoutctl budget show`` and
``set``, and through them the macOS app's Settings pane.

The writer is line-based rather than a YAML round-trip because
``scout-config.yaml`` is not single-purpose — it doubles as bootstrap state
(version stamps, connectors, schedule) written by several producers. A pyyaml
round-trip would strip every comment in it, and a whole-file rewrite risks
dropping a subtree a newer bootstrap wrote.
"""

from __future__ import annotations

import math
import re
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from scout import paths, safe_write
from scout.scripts._config_scan import section_end, top_level_key
from scout.scripts.budget_check import CONFIG_BOUNDS, BudgetConfig, config_from_text, load_config_with_source
from scout.yaml_safe import load_yaml

# Dataclass field name -> canonical YAML key under `budget:`.
FIELD_TO_YAML_KEY = {
    "daily_budget_usd": "daily_usd",
    "window_hours": "window_hours",
    "skip_threshold_pct": "skip_at_pct",
    "failure_backoff_min": "failure_backoff_minutes",
}

# Keys whose presence in a dotted `.scout-config.yaml` means someone believes
# that file configures the budget. It does not — see warn_if_legacy_dotfile.
_DOTFILE_BUDGET_MARKERS = (
    "daily_budget_estimate_usd",
    "rate_limit_window_hours",
    "skip_threshold_pct",
    "failure_backoff_minutes",
    "daily_usd",
    "skip_at_pct",
)


def show_payload(data_dir: Path | None = None) -> dict[str, Any]:
    """The effective budget config plus the gate it computes to.

    This dict IS the `scoutctl budget show --json` contract that scout-app's
    BudgetSettingsService decodes. The two derived fields are served from here
    so the app has an authoritative value to check its own arithmetic against.
    """
    config_path = paths.config_path(data_dir)
    config, source = load_config_with_source(config_path)
    return {
        "config_path": str(config_path),
        "source": source,
        "daily_usd": config.daily_budget_usd,
        "window_hours": config.window_hours,
        "skip_at_pct": config.skip_threshold_pct,
        "failure_backoff_minutes": config.failure_backoff_min,
        "window_budget_usd": config.window_budget_usd,
        "skip_threshold_usd": config.skip_threshold_usd,
    }


# The daily budgets `raise_to_usd` offers are multiples of this.
RAISE_STEP_USD = 5


def raise_to_usd(config: BudgetConfig, spent_usd: float) -> float | None:
    """A higher daily budget at which the gate lets a run start now, or None.

    The next multiple of $5 whose skip threshold is above ``spent_usd`` (the
    window's spend): enough for the next run to start, and no more, because the
    owner decides how far to go. None when the gate isn't holding runs back, and
    when no small raise is the answer: a daily budget of 0 is the choice to spend
    nothing, and a 0% skip threshold skips every run whatever the budget.
    """
    if spent_usd < config.skip_threshold_usd or config.daily_budget_usd <= 0 or config.skip_threshold_pct <= 0:
        return None
    # The threshold is rounded to cents twice, so two cents above the spend is always over it.
    needed = (spent_usd + 0.02) / (config.skip_threshold_pct / 100) * 24 / config.window_hours
    raised = math.ceil(needed / RAISE_STEP_USD) * RAISE_STEP_USD
    if replace(config, daily_budget_usd=raised).skip_threshold_usd <= spent_usd:
        return None
    return float(raised)


def warn_if_legacy_dotfile(data_dir: Path | None = None) -> str | None:
    """Warn when a dotted ``.scout-config.yaml`` carries budget keys.

    Nothing reads that file — ``paths.config_path`` documents it as a dotfile no
    code path ever wrote, dead since #207/#202 — but it reads like live
    configuration, which is how a far tighter gate than anyone intended stayed
    invisible for months. Returns the warning text, or None when there's nothing
    to say.
    """
    dotted = (data_dir or paths.data_dir()) / ".scout-config.yaml"
    try:
        text = dotted.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if not any(marker in text for marker in _DOTFILE_BUDGET_MARKERS):
        return None
    return (
        f"{dotted} carries budget keys but is read by nothing — the live file is "
        "scout-config.yaml (no dot). Values in the dotted file have no effect; "
        "`scoutctl budget set` writes the file that does."
    )


class BudgetWriteError(Exception):
    """A `budget set` could not be applied. Carries a user-facing message."""


_BLOCK_HEADER = "budget:"
_INDENTED_KEY_RE = re.compile(r"""^(\s+)(["']?)([A-Za-z_][A-Za-z0-9_]*)\2\s*:""")
_APPENDED_BLOCK_COMMENT = (
    "# Budget gating for scheduled runs — inspect with `scoutctl budget show`.\n"
    "# Written by `scoutctl budget set`; safe to edit by hand.\n"
)


def validate_updates(updates: dict[str, float | int]) -> None:
    """Raise :class:`BudgetWriteError` on any out-of-range value.

    The read path falls back to the default with a warning on a bad value —
    tolerance belongs there, because a mangled vault must never block a run. A
    `set` is a deliberate user action, so the same value is an error: storing
    something the gate will ignore would leave the UI showing a lie.
    """
    for field_name, value in updates.items():
        if field_name not in CONFIG_BOUNDS:
            raise BudgetWriteError(f"unknown budget field: {field_name}")
        low, high = CONFIG_BOUNDS[field_name]
        if not (low <= value <= high):
            raise BudgetWriteError(
                f"{FIELD_TO_YAML_KEY[field_name]}={value} is outside the usable range [{low}, {high}]"
            )


def _fmt(value: float | int) -> str:
    """Emit the value the way a person writes it: 90, not 90.0; 12.5 stays 12.5."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _find_block_start(lines: list[str]) -> int | None:
    """Index of the line that opens the top-level ``budget:`` key, or None.

    Matched at zero indent only — a `budget:` key nested under some other
    subtree is a different key, the same rule the read-side scanner follows. The
    last one when the file has several: that is the one every reader takes.
    """
    found = None
    for i, line in enumerate(lines):
        if (opened := top_level_key(line)) and opened[0] == "budget":
            found = i
    return found


def _find_block_end(lines: list[str], start: int) -> int:
    """Index one past the block's last content line.

    Blank lines and left-margin comments before the next top-level key are
    excluded, so an inserted key lands beside its siblings.
    """
    end = section_end(lines, start)
    while end > start + 1 and (not lines[end - 1].strip() or lines[end - 1][0] == "#"):
        end -= 1
    return end


def _block_indent(lines: list[str], start: int, end: int) -> str:
    """The indent of the block's own keys: its first content line's."""
    for line in lines[start + 1 : end]:
        content = line.lstrip()
        if content and content[0] != "#":
            return line[: len(line) - len(content)]
    return "  "


def _expand_inline(lines: list[str], start: int) -> list[str]:
    """``lines`` with a ``budget: {…}`` written as a block, one key per line, holding the same values.

    Only a plain mapping (or nothing) is rewritten; a comment after it stays. Raises :class:`BudgetWriteError` for
    anything else, which has no key this writer could change.
    """
    refuse = BudgetWriteError(
        "the `budget:` line in scout-config.yaml can't be edited safely, so nothing was written. "
        "Put each budget setting on its own line under `budget:`, then try again"
    )
    chunk = "".join(lines[start : section_end(lines, start)])
    try:
        root = yaml.compose(chunk, Loader=yaml.SafeLoader)
        held = load_yaml(chunk)["budget"]
    except (yaml.YAMLError, RecursionError) as e:
        raise refuse from e
    if not isinstance(root, yaml.MappingNode) or not isinstance(held, dict | None):
        raise refuse
    mark = root.value[0][1].end_mark
    last = start + mark.line
    rest = lines[last][mark.column :].strip() if last < len(lines) else ""
    if rest and not rest.startswith("#"):
        raise refuse
    header = f"{_BLOCK_HEADER}  {rest}\n" if rest else f"{_BLOCK_HEADER}\n"
    body = yaml.safe_dump(held, sort_keys=False, allow_unicode=True) if held else ""
    return [*lines[:start], header, *(f"  {line}" for line in body.splitlines(keepends=True)), *lines[last + 1 :]]


def _append_block(text: str, yaml_updates: dict[str, float | int]) -> str:
    """Append a complete ``budget:`` block, filling the unspecified knobs with the values in effect.

    Writing all four rather than only what was passed means the file states the
    whole gate, so the next reader (human or `budget show`) sees the real
    configuration instead of a partial override plus invisible defaults. A value
    an older `plan:`/`thresholds:` block sets is carried over: this block wins
    over those, so a default here would silently undo it.
    """
    config, _ = config_from_text(text)
    complete: dict[str, float | int] = {key: getattr(config, field) for field, key in FIELD_TO_YAML_KEY.items()}
    complete.update(yaml_updates)
    body = "".join(f"  {key}: {_fmt(value)}\n" for key, value in complete.items())
    prefix = text if not text or text.endswith("\n") else text + "\n"
    return f"{prefix}\n{_APPENDED_BLOCK_COMMENT}{_BLOCK_HEADER}\n{body}"


def apply_updates(text: str, updates: dict[str, float | int]) -> str:
    """Return ``text`` with the canonical ``budget:`` block updated in place.

    Only the scalar lines for keys in ``updates`` are rewritten. Every other byte
    — other subtrees, comments, blank lines, the trailing-newline convention —
    is preserved, except that a ``budget: {…}`` on one line becomes a block. Pure:
    no filesystem, so the byte-preservation guarantee is testable directly.
    """
    yaml_updates = {FIELD_TO_YAML_KEY[field]: value for field, value in updates.items()}
    lines = text.splitlines(keepends=True)

    start = _find_block_start(lines)
    if start is None:
        return _append_block(text, yaml_updates)
    if (opened := top_level_key(lines[start])) and opened[1]:
        lines = _expand_inline(lines, start)

    end = _find_block_end(lines, start)
    block_indent = _block_indent(lines, start, end)
    remaining = dict(yaml_updates)
    for i in range(start + 1, end):
        match = _INDENTED_KEY_RE.match(lines[i])
        # A key at another indent belongs to a block inside this one.
        if match is None or match.group(1) != block_indent or match.group(3) not in yaml_updates:
            continue
        key = match.group(3)
        remaining.pop(key, None)
        newline = "\n" if lines[i].endswith("\n") else ""
        lines[i] = f"{block_indent}{key}: {_fmt(yaml_updates[key])}{newline}"

    if remaining:
        if not lines[end - 1].endswith("\n"):
            lines[end - 1] += "\n"
        lines[end:end] = [f"{block_indent}{key}: {_fmt(value)}\n" for key, value in remaining.items()]

    return "".join(lines)


def _check_edit(before: str, after: str, updates: dict[str, float | int]) -> None:
    """Raise :class:`BudgetWriteError` unless the gate reads every update back from ``after`` and nothing else in the
    file changed. A file that isn't valid YAML to begin with gets the first check only."""
    config, _ = config_from_text(after)
    wrong = [FIELD_TO_YAML_KEY[field] for field, value in updates.items() if getattr(config, field) != value]
    if not wrong:
        try:
            old = load_yaml(before) or {}
        except yaml.YAMLError:
            return
        try:
            new = load_yaml(after)
        except yaml.YAMLError:
            new = None
        if isinstance(old, dict) and isinstance(new, dict):
            named = {FIELD_TO_YAML_KEY[field]: value for field, value in updates.items()}
            old_budget, new_budget = old.pop("budget", None) or {}, new.pop("budget", None) or {}
            if old == new and new_budget == {**new_budget, **old_budget, **named}:
                return
    raise BudgetWriteError(
        "scout-config.yaml is written in a way this command can't edit safely"
        + (f" (the budget check wouldn't use the new {', '.join(wrong)})" if wrong else "")
        + ", so nothing was written. Put each budget setting on its own line under `budget:`, then try again"
    )


def _mtime_ns(path: Path) -> int | None:
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def write_budget(
    updates: dict[str, float | int],
    *,
    data_dir: Path | None = None,
    max_attempts: int = 4,
) -> dict[str, Any]:
    """Apply ``updates`` to the vault config; return the resulting show payload.

    Re-reads and re-applies if the file changes between our read and our
    replace, matching the app's ``GuardedFileWrite`` contract. scout-config.yaml
    has several producers — bootstrap writes version stamps and connectors into
    it — so a blind write can silently drop a concurrent one.
    """
    validate_updates(updates)
    target = paths.require_data_dir(data_dir)
    config_path = paths.config_path(target)

    for _ in range(max_attempts):
        try:
            text = config_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            text = ""
        except OSError as e:
            raise BudgetWriteError(f"cannot read {config_path}: {e}") from e
        except UnicodeDecodeError as e:  # writing it back would lose the bytes that can't be read
            raise BudgetWriteError(f"{config_path} isn't valid UTF-8; save it as UTF-8 first") from e
        mtime_at_read = _mtime_ns(config_path)

        updated = apply_updates(text, updates)
        _check_edit(text, updated, updates)
        if updated == text:
            return show_payload(target)

        # A concurrent writer landed between our read and now → loop and
        # reapply onto their content rather than overwriting it.
        if _mtime_ns(config_path) != mtime_at_read:
            continue

        try:
            safe_write.atomic_write_text(config_path, updated)
        except OSError as e:
            raise BudgetWriteError(f"cannot write {config_path}: {e}") from e
        return show_payload(target)

    raise BudgetWriteError(f"{config_path} kept changing under us — another writer is active; nothing was written")


__all__ = [
    "FIELD_TO_YAML_KEY",
    "RAISE_STEP_USD",
    "BudgetWriteError",
    "apply_updates",
    "raise_to_usd",
    "show_payload",
    "validate_updates",
    "warn_if_legacy_dotfile",
    "write_budget",
]
