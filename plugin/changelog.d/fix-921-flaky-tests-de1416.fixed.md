- **Tests that failed now and then on a busy CI runner check what they guard instead of racing a clock, and CI
  names a new flake instead of going red** (`engine/tests/`, `.github/workflows/plugin-test.yml`, #921). Over 200
  `plugin-test` runs, a loaded macOS runner took far longer than the tests allowed for work that was never wrong:
  - the write gate's hundreds-of-paths tests count how often the protected roots are built (once, not once per
    path) and the processes the gate starts, not seconds;
  - the eval harness's overrun test stops the runner once its session has started, however long the runner's own
    steps took, instead of after 45 real seconds;
  - the glob matcher's no-hang test and the Lab's long-line parse tests time the CPU the work takes, not the wall
    clock;
  - the gate's own `git` queries (`scout.kb.git_read.GIT_TIMEOUT_S`, still 5 s in a run) get a minute in tests, so
    a slow `git config` no longer turns an allowed command into a deny;
  - the tests that run the real runner, the run broker or zsh, and the login refresh's SIGTERM test, give those
    processes a hang guard's time to start and to be reaped, not a speed limit.

  CI's two pytest steps now give a failed test one retry (`--retry-failed-once`, in `tests/conftest.py`, no new
  dependency). A test that passes on it is named in the job's summary, as a warning on the run and in the JUnit
  XML; one that fails twice fails the job, as does one whose teardown failed too (it isn't retried), and each
  process (each xdist worker) retries at most 10 failures.
