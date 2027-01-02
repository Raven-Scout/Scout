- **`scoutctl telegram setup` connects Scout to Telegram in three guided steps** (`engine/scout/telegram_setup.py`).
  You paste your bot's token (it stays hidden), tap Start in Telegram, and get a test message. Scout accepts only the
  private chat that sends back a one-time code, saves the token and chat id in `~/.scout-secrets/` only after the test
  message went out, and turns the `telegram` connector on in the vault. Its last question
  offers to answer the messages you send, with No as the default. Run it again to send a test,
  renew the token or switch bots; a scheduled run can't run it.
