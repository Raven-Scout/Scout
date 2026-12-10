- **A poller never stacks a second engine read behind a slow one** (#938). The Changes tab, engine health, run
  ledger and schedule readers skip a timer tick while their previous `scoutctl` call is still running; a file
  change or an action of yours still reads at once.
