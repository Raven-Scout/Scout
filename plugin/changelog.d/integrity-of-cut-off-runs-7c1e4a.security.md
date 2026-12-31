- A run that is killed, or cut off by a power cut or a restart, now gets the check of Scout's protected files that
  every other run gets when it ends. Before, a change such a run had committed to a runner script, the agent settings
  or the schedule stayed, and the next run took it as the way things should be. Scout now puts it back within minutes,
  or before the next run at the latest, and run health says so.
