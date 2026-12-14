"""Inbound Telegram messages: an on-disk ledger and a cheap-ack classifier.

Finished, but off by default. Nothing here runs until a ``source: telegram``
trigger exists: the trigger engine's Telegram source
(:mod:`scout.triggers.sources.telegram`) is what polls the bot, fills the ledger
and starts a respond run. To turn it on, set up outbound Telegram first (the bot
token and chat id in ``~/.scout-secrets/telegram-bot-token`` and
``telegram-chat-id``; see ``scout/docs/connectors/telegram-setup.md``), run
``/scout-update`` so the vault has ``RESPOND.md`` and ``run-respond.sh``, then
create ``<vault>/.scout-state/triggers.yaml`` with::

    schema_version: 1
    triggers:
      - id: telegram-respond
        source: telegram
        match: { type: message }
        action: { kind: run_skill, skill: scout-respond, runner: run-respond.sh }
        daily_fire_cap: 20
        cooldown_seconds: 600

Delete that trigger (or the file) to turn it off. ``scoutctl telegram
inbound-status`` shows whether the poller is running. User docs:
``plugin/README.md``, "Event triggers and Telegram replies".
"""
