- **Switching Scout to another Telegram bot no longer loses messages when replies are on** (`engine/scout/telegram_inbound/ledger.py`).
  The old bot's place in the message queue was used for the new one, which could hide everything you sent it.
  `scoutctl telegram setup` now sets the old record aside.
