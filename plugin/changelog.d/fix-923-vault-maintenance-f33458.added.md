- **`scoutctl bootstrap doctor` notices the vault's stores growing** (#923). It warns when git's maintenance lock is
  more than a day old (git has stopped packing), when the git store holds more than 20,000 loose objects, when more
  than 10 worktree records point at folders that are gone, and when `.scout-logs` or `.scout-cache` passes 200 MB or
  `.scout-state` 50 MB (naming the largest entry). A warning's text names the doubling band a figure is in, not the
  figure, so marking it reviewed holds until the next doubling. The checks read the folders and start no process.
