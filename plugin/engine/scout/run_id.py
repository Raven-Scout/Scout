"""A run's id: one value that joins every row a scheduled run leaves behind (#941).

Whatever starts a runner mints one (:func:`for_spawn`): the schedule tick, Run now, a one-off run and a
connector-event trigger. It reaches the runner as ``SCOUT_RUN_ID`` beside ``SCOUT_RUN_ID_FRESH=1``.
``scout/scripts/scout-lock.sh`` keeps it only with that flag, clears the flag, and mints its own otherwise
(a run started by hand, or a runner started from inside another run, which inherited that run's id),
so every process the run starts sees the run's own id. Its rows carry it as ``run_id``: the run ledger
(``run-outcomes.jsonl``), ``run-events.jsonl``, the connector-call log, ``session-tokens.jsonl``, the
engine error log and the tick's ``pid_spawned`` event; the repository lease's id ends with it.

A row from before #941, or from a process outside a run, has no ``run_id``: readers must take its
absence as "not known", never as an error. :func:`current` is what a writer stamps, and gives None for
a value that isn't an id (an empty or forged environment), so a bad value never reaches a row.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, MutableMapping
from typing import Any

ENV = "SCOUT_RUN_ID"
FRESH_ENV = "SCOUT_RUN_ID_FRESH"
FIELD = "run_id"
# A ULID from the engine (26), or the runner's own "<UTC stamp>-<pid>-<random>"; 64 at most, so the
# lease id "<runner>-<mode>-<run id>" stays inside the lease's 120.
RUN_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{7,63}")


def valid(value: object) -> bool:
    return isinstance(value, str) and RUN_ID_RE.fullmatch(value) is not None


def mint() -> str:
    from scout.ids import new_ulid

    return new_ulid()


def current(env: Mapping[str, str] | None = None) -> str | None:
    """This process's run id, from ``SCOUT_RUN_ID``; None outside a run or for a value that isn't one."""
    value = (os.environ if env is None else env).get(ENV, "")
    return value if valid(value) else None


def for_spawn(env: MutableMapping[str, str]) -> str:
    """Mint a run id for a runner about to be started with ``env``, and put it there. Returns the id.

    Always a new one: ``env`` is often a copy of this process's own, which may be a run's.
    """
    run_id = mint()
    env[ENV] = run_id
    env[FRESH_ENV] = "1"
    return run_id


def stamp(row: dict[str, Any], env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """``row`` with this process's run id as ``run_id``, when it has one; a ``run_id`` already there stays."""
    run_id = current(env)
    if run_id is not None and FIELD not in row:
        row[FIELD] = run_id
    return row


__all__ = ["ENV", "FIELD", "FRESH_ENV", "RUN_ID_RE", "current", "for_spawn", "mint", "stamp", "valid"]
