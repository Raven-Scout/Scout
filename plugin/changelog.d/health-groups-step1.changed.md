- **Health problems are sorted by what they ask of you** (`engine/scout/health_groups.py`,
  `engine/scout/doctor_items.py`). Every run-health finding now says which `check` it comes from, its
  `group` (`broken`, `waiting`, `fix`, `guarded` or `fyi`) and an `action` the app can offer, and
  `scoutctl bootstrap doctor --json` adds `items`: every error, warning (reviewed ones included) and note
  as a grouped item. An engine push Scout's checks stopped is `guarded`, not red, unless one run keeps
  asking (three times or more in seven days); a push stopped because it carried a secret waits for you.
  A restored integrity break waits instead of turning red, rate-limited runs are for your information, and
  the unbrokered-commit warning points at the kept vault edit that `/scout-update` can't replace. The
  doctor's own verdict and exit code don't change, and a red finding that only moved to a lower group sends
  no "recovered" message.
