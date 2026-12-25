"""The ``agent_sessions`` config block (spec §4.11), read through :mod:`scout.typed_config` (#943)."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path

from scout import typed_config
from scout.typed_config import THE_FILE, ScoutConfig, bool_default, int_default


@dataclass(frozen=True)
class AgentSessionsSettings:
    stale_after_days: int = int_default("agent_sessions.stale_after_days")
    running_window_seconds: int = int_default("agent_sessions.running_window_seconds")
    pr_refresh_minutes: int = int_default("agent_sessions.pr_refresh_minutes")
    pr_fetch_cap: int = int_default("agent_sessions.pr_fetch_cap")
    transcript_window_days: int = int_default("agent_sessions.transcript_window_days")
    done_visible_hours: int = int_default("agent_sessions.done_visible_hours")
    render_max_per_bucket: int = int_default("agent_sessions.render_max_per_bucket")
    use_gh: bool = bool_default("agent_sessions.use_gh")
    desktop_support_dir: str | None = None
    claude_home: str | None = None

    @classmethod
    def from_config(cls, cfg: ScoutConfig) -> AgentSessionsSettings:
        return cls(
            stale_after_days=cfg.get_int("agent_sessions.stale_after_days"),
            running_window_seconds=cfg.get_int("agent_sessions.running_window_seconds"),
            pr_refresh_minutes=cfg.get_int("agent_sessions.pr_refresh_minutes"),
            pr_fetch_cap=cfg.get_int("agent_sessions.pr_fetch_cap"),
            transcript_window_days=cfg.get_int("agent_sessions.transcript_window_days"),
            done_visible_hours=cfg.get_int("agent_sessions.done_visible_hours"),
            render_max_per_bucket=cfg.get_int("agent_sessions.render_max_per_bucket"),
            use_gh=cfg.get_bool("agent_sessions.use_gh"),
            desktop_support_dir=_text(cfg.get_optional_str("agent_sessions.desktop_support_dir")),
            claude_home=_text(cfg.get_optional_str("agent_sessions.claude_home")),
        )


def _text(value: str | None) -> str | None:
    """``value`` trimmed; blank is unset."""
    return (value or "").strip() or None


def load_settings(data_dir: Path | None = None) -> AgentSessionsSettings:
    """The vault's settings. A bad value is its default, with a line on stderr: a mangled file never blocks a run.
    An unknown key isn't named here, only by the doctor: this goes into the run's log, which is searched for
    rate-limit words after a failure, and an unknown key can be any text."""
    cfg = typed_config.load(data_dir)
    for p in cfg.problems_in("agent_sessions", THE_FILE):
        if p.setting or p.key in ("agent_sessions", THE_FILE):
            print(f"scout-config: {p.key}: {p.message}", file=sys.stderr)
    return AgentSessionsSettings.from_config(cfg)


__all__ = ["AgentSessionsSettings", "load_settings"]
