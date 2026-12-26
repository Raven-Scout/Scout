"""Scripted loopback-only fake of Google's Gemini API for Antigravity conformance probing (plan 2E.1).

Re-exports :class:`FakeGemini`, :class:`ScriptedTurn`, and :data:`LOOPBACK_HOSTS` from
:mod:`scout.agent_runtimes.fake_models` so callers importing either module share one implementation.
"""

from __future__ import annotations

from scout.agent_runtimes.fake_models import LOOPBACK_HOSTS, FakeGemini, ScriptedTurn

__all__ = ["LOOPBACK_HOSTS", "FakeGemini", "ScriptedTurn"]
