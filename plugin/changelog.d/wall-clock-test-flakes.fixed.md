- **Engine tests that guard a slow path count the work instead of timing it** (`engine/tests/`). Wall-clock
  limits kept failing on loaded macOS CI runners, where a test runs up to 20 times slower than on a dev Mac
  (a 0.06 s split failed a 1 s limit at 1.34 s); the one retry CI gives a failed test (#1061) kept the
  build green and hid them. Tests that guard an algorithmic blow-up now assert calls, nodes expanded, lines
  compared, polls or table reads, or time a same-runner control where the cost is inside the regex engine.
  Tests that check a wait ends put their bound between the short wait and the alternative (the long default
  or a hang) at ten or more times the run. Integration tests' subprocess timeouts are hang ceilings of 60 to
  120 s. `test_a_missing_scoutctl_raises_the_floor` no longer runs the script with `PATH=/usr/bin:/bin`,
  which on macOS meant the Command Line Tools' `python3` and `git` shims; it timed out at 30 s on CI.
