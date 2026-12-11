- **A poller never stacks a second engine read behind a slow one** (#938). The Changes tab, engine health, run
  ledger and schedule readers skip a timer tick while their previous `scoutctl` call is still running; a file
  change or an action of yours still reads at once. A read still running after three of its poller's intervals
  counts as hung, so the next tick reads again instead of waiting for it forever, up to two reads at once; a hung
  read that answers late never replaces a newer schedule.
