- **A search over MCP no longer spends its whole time budget listing the vault** (`engine/scout/kb/listing.py`,
  `engine/scout/mcp_server.py`). Every search walked and labelled the whole vault first, whatever its scope, and on an
  overloaded computer that alone could take longer than the 20 seconds a search has, so it failed without reading a
  note. `scoutctl mcp serve` now keeps the last list between searches and renews it beside them: a search waits up to
  2 seconds for the new one, then uses the last one and says how old it is (`listing_age_s`). Every note it returns is
  still read and labelled again first. This is for the owner's own agent (`profile: owner`, trusted); any other agent's
  searches list the vault as before.
- The two "ask again in a minute" answers of `scoutctl mcp serve` say what happened: that the listing goes on
  meanwhile, and that an answer is kept only if it comes in time.
