- **`scoutctl changes digest` refuses a reader that doesn't see the whole vault** (`SCOUT_READER` set to a delegate, an
  agent or `elsewhere`; exit 3): it quotes change summaries and wishlist titles, which can name notes that reader may
  not see. It still runs in a delegate's own mirror, which holds only what that delegate sees.
