"""The scheduled runs' OS-level write sandbox (spec docs/superpowers/specs/2026-11-15-run-write-sandbox-design.md)."""

# The run broker's socket (:mod:`scout.sandbox.broker`). Here so that asking whether a call belongs to a run with a
# broker doesn't load the broker.
ENV_SOCKET = "SCOUT_RUN_BROKER"
