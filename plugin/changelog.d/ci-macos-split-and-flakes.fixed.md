- **A stopped run no longer leaves its sign-in check or a pre-session hook running** (`engine/scout/run_start.py`,
  `engine/scout/run_login_refresh.py`). A stop (Ctrl-C, a closed terminal, the lock reaper) that arrived in the moment
  the check or a hook was being started ended the run but not the process it had just started, which then ran on with
  no time limit. The stop now waits until the run knows that process, and stops it too.
