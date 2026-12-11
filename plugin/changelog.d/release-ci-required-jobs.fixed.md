- **A release's CI gate judges the jobs that gate a merge, not each workflow run's conclusion**
  (`engine/scout/scripts/release_ci.py`, used by `scripts/release.sh finalize` and `rc`). It now reads each
  required run's jobs (`gh run view RUN --json jobs`) and passes a workflow when its aggregate job, the
  check the merge ruleset requires (`app-ci`, `plugin-test`, `plugin-lint`, `contract`), and every other job
  of the run passed or skipped. Jobs listed in `ADVISORY_JOBS`, app-ci's non-blocking Xcode 27 leg so far,
  are shown but neither waited for nor judged. That leg runs on pushes to main only and failed there, which
  made app-ci's run conclusion `failure` and refused v0.18.33 although every required check had passed (it
  shipped with `--allow-failed-ci`). Any other job that did not pass still refuses the release, a run
  without a passing aggregate job never passes, a run or jobs lookup that keeps failing still fails
  closed, and `--allow-failed-ci` covers the same cases as before. A test parses the required workflows so
  that each aggregate job needs every job except the advisory ones.
