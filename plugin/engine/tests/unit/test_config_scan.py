"""The line reader of scout-config.yaml that the budget gate, the heartbeat and the log cap share."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from scout import log_retention
from scout.scripts._config_scan import scan_overrides, section_keys
from scout.scripts.budget_check import config_from_text
from scout.scripts.heartbeat import load_config

_NESTED = {("budget", "daily_usd"): "daily", ("budget", "window_hours"): "window"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        # A block inside the section doesn't end it, and its keys aren't the section's.
        ("budget:\n  per_runtime:\n    x:\n      daily_usd: 1\n  window_hours: 7\n", {"window": "7"}),
        ("budget:\n  daily_usd: 7\n  some-id:\n    daily_usd: 1\n", {"daily": "7"}),
        ("budget:\n  note: |\n    daily_usd: 1\n  daily_usd: 7\n", {"daily": "7"}),
        # A key the pattern doesn't match still ends the section before it.
        ("budget:\n  daily_usd: 7\nother-key:\n  daily_usd: 1\n", {"daily": "7"}),
        ("other:\n  budget:\n    daily_usd: 1\n", {}),
        # On one line, over several, and beside a mistake elsewhere in the file.
        ("budget: {daily_usd: 7}\n", {"daily": "7"}),
        ('budget: {daily_usd: "7", per_runtime: {x: {window_hours: 1}}}  # mine\n', {"daily": "7"}),
        ("budget: {\n  daily_usd: 7,\n  window_hours: 3\n}\nz: 1\n", {"daily": "7", "window": "3"}),
        ("budget: {daily_usd: 7}\nz: [\n", {"daily": "7"}),
        ("z: &b {daily_usd: 7}\nbudget: *b\n", {"daily": "7"}),
        ("budget: {daily_usd: 7}\nbudget:\n  daily_usd: 9\n", {"daily": "9"}),
        ("budget: {daily_usd: 7\n", {}),
        ("budget: " + "[" * 5000 + "\n", {}),
        ("budget: 7\n", {}),
        ("budget: {daily_usd: }\n", {}),
        # Quoted keys, a comment on the header, and comments at any indent.
        ("\"budget\":  # mine\n# note\n      # note\n  'daily_usd': 7  # note\n", {"daily": "7"}),
    ],
)
def test_the_direct_children_of_a_section_are_read(text: str, expected: dict[str, str]) -> None:
    assert scan_overrides(text, nested_keys=_NESTED) == expected


def test_section_keys_lists_only_direct_children() -> None:
    assert section_keys("a:\n  b:\n    c: 1\n  d: 2\ne: 3\n", "a") == ["b", "d"]
    assert section_keys("a: {b: {c: 1}, d: 2}\ne: 3\n", "a") == ["b", "d"]


@pytest.mark.parametrize("nested_first", [True, False])
def test_every_setting_counts_beside_an_inner_block(tmp_path: Path, nested_first: bool) -> None:
    def section(name: str, *keys: str) -> str:
        inner = "  inner:\n    deeper:\n      x: 1\n"
        own = "".join(f"  {key}\n" for key in keys)
        return f"{name}:\n{inner + own if nested_first else own + inner}"

    text = (
        section("budget", "daily_usd: 7", "window_hours: 7", "skip_at_pct: 50")
        + section("off_peak", "start: 22")
        + section("heartbeat", "min_gap_minutes: 30")
        + section("logs", "max_mb: 2")
    )
    config = tmp_path / "scout-config.yaml"
    config.write_text(text)
    budget, source = config_from_text(text)
    assert (budget.daily_budget_usd, budget.window_hours, budget.skip_threshold_pct, source) == (7, 7, 50, "vault")
    heartbeat = load_config(config)
    assert (heartbeat.off_peak_start, heartbeat.min_gap_minutes) == (22, 30)
    assert log_retention.setting(tmp_path) == (2, None)


def test_every_setting_counts_on_one_line(tmp_path: Path) -> None:
    text = "budget: {daily_usd: 7}\noff_peak: {start: 22}\nheartbeat: {min_gap_minutes: 30}\nlogs: {max_mb: 2}\n"
    config = tmp_path / "scout-config.yaml"
    config.write_text(text)
    assert config_from_text(text)[0].daily_budget_usd == 7
    assert (load_config(config).off_peak_start, load_config(config).min_gap_minutes) == (22, 30)
    assert log_retention.setting(tmp_path) == (2, None)


def test_a_file_in_the_usual_shape_never_imports_pyyaml() -> None:
    """The gate runs before every session; pyyaml is loaded only for a section written on one line (#74)."""
    code = (
        "import sys\n"
        "from scout.scripts.budget_check import config_from_text\n"
        "text = 'user: {name: Alex}\\nbudget:\\n  per_runtime:\\n    x: {a: 1}\\n  daily_usd: 7\\n'\n"
        "assert config_from_text(text)[0].daily_budget_usd == 7\n"
        "assert 'yaml' not in sys.modules\n"
        "assert config_from_text('budget: {daily_usd: 8}')[0].daily_budget_usd == 8\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=False)
    assert done.returncode == 0, done.stderr
