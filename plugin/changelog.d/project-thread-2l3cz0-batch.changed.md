- **`scoutctl inbox review` groups what waits by what accepting it does**, and says why an item can't go in a batch.
  `--json` prints what it did before; the new `--digest --json` has the groups.
- Accepting a proposal that looks like it holds a password, key or token is refused.
- Each commit that accepts a proposal names it in `Scout-Proposal`, `Scout-Delegate`, `Scout-Landing` and
  `Scout-Batch` lines. An accept cut short between its commit and Scout's record is settled at the next review, and
  Health reports a commit that claims an accept Scout has no record of.
- Health says how many waiting proposals of each kind there are and how many can be accepted together. A wrap
  may say how many you accepted from agents.
