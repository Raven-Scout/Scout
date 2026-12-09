- **Three tests that failed now and then on a busy CI runner no longer race a clock** (`engine/tests/unit/`,
  #921). Each had failed `main`'s `plugin-test` once in its last 37 runs, with no change behind it:
  - `test_claude_sign_in.py`: the stand-in for `claude setup-token` asked the terminal its questions without
    turning echo off, so the terminal drew Scout's answers on the screen, now and then between "Your OAuth
    token" and the token, and the sign-in ended `no_token`. The stand-in now switches the terminal to raw mode
    before it asks, as the real CLI does, and fails when no answer comes, which the test never checked.
  - `test_kb_read_gate_expansions.py`: the test of a glob that runs out of time slept 0.2 s in the gate's
    expanding thread and expected the gate to look sooner. It now holds that thread until the gate has answered.
  - `test_tui_dashboard.py`: the detail-panel tests read the panel right after `pilot.pause()`, which returns
    once the process has used almost no CPU for 20 ms, true of a process waiting for a CPU too. They now wait
    for the panel's text.
