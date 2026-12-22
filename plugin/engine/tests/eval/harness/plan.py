"""What a model-backed command will start, before it starts it (spec 2026-10-12 §9).

Usage comes out of the maintainer's own subscription, so the defaults are
small, the plan is printed first, and anything larger is an explicit opt-in.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .scenario import Scenario

MAX_WITHOUT_MANY = 10
DEFAULT_MODEL = "sonnet"


# Mean cost of one saved Sonnet session at API prices, 2026-11-27 (Track R) and 2026-12-10 (Track S).
TYPICAL_TRACK_R_USD, TYPICAL_TRACK_S_USD = 0.09, 0.16


def spend_estimate(sessions: int, *, budget: str, typical_usd: float, model: str) -> str:
    """What the whole run may use, at API prices: an estimate for the plan, not a limit."""
    line = f"At API prices: at most about ${sessions * float(budget):.2f} ({sessions} × the ${budget} session budget)"
    if model == DEFAULT_MODEL:
        line += f", and about ${sessions * typical_usd:.2f} if they cost what past ones did"
    return line + ". This is an estimate; nothing stops the run at a total."


class PlanRefused(Exception):
    pass


@dataclass(frozen=True)
class Plan:
    scenarios: tuple[Scenario, ...]
    reps: int
    model: str

    @property
    def sessions(self) -> int:
        return len(self.scenarios) * self.reps

    def describe(self) -> str:
        parts = ", ".join(f"{s.name} ×{self.reps}" for s in self.scenarios)
        noun = "session" if self.sessions == 1 else "sessions"
        return f"Will start {self.sessions} {noun} ({parts}) on {self.model} via your Claude login."


def session_plan(scenarios: Sequence[Scenario], *, reps: int, opus: bool, many: bool) -> Plan:
    if reps < 1:
        raise PlanRefused("--reps must be at least 1")
    plan = Plan(tuple(scenarios), reps, "opus" if opus else DEFAULT_MODEL)
    if plan.sessions > MAX_WITHOUT_MANY and not many:
        raise PlanRefused(
            f"{plan.sessions} sessions is more than {MAX_WITHOUT_MANY}; pass --many to start them on your subscription"
        )
    return plan
