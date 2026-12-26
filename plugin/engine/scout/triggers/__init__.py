"""Event-trigger engine (v1 polling) — fires on events, not time.

Spec: docs/specs/event-triggers.md. The schedule dispatcher fires on time;
this package adds the second fire-condition source: external events (Slack
mentions, GitHub notifications) and internal engine events, declared in the
vault's ``.scout-state/triggers.yaml`` and evaluated at the top of every
5-minute ``schedule_tick``.

Finished, but off by default. No ``triggers.yaml`` ships, and with no file
:func:`scout.triggers.engine.evaluate` returns at once, so a fresh install has
no triggers. To turn them on, create ``<vault>/.scout-state/triggers.yaml``
(``schema_version: 1`` and a ``triggers:`` list; each entry needs ``id``,
``source``, ``match.type``, ``action.kind`` and ``daily_fire_cap``), then check it
with ``scoutctl trigger validate``. The next tick picks it up. To turn them off,
delete the file, or set ``enabled: false`` on one trigger. The manifest's
``triggers_v1`` flag stays ``False``: it only tells Scout.app whether to show
triggers, and gates nothing in the engine. User docs: ``plugin/README.md``,
"Event triggers and Telegram replies".
"""

from __future__ import annotations
