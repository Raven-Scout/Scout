- **A `scout-config.yaml` that isn't valid UTF-8 no longer stops runs** (`engine/scout/config_text.py`,
  `engine/scout/scripts/budget_check.py`, `templates/scripts/scout-tz.sh.tmpl`). One bad byte, for example an accented
  letter saved in another encoding, made the budget check fail, and every scheduled run was skipped. The settings that
  can be read now still apply, with a warning in the run's log: a budget you lowered stays low, and the heartbeat, the
  scheduler, the hooks' time limits, the model and the timezone keep your settings too. `scoutctl budget set` refuses
  to rewrite such a file until it is saved as UTF-8. Where you allowed a model on this machine, a run whose slot names
  no runtime is still skipped if no `agent_runtimes.default` can be read, because the damaged part may have named that
  model. Until the file is
  saved as UTF-8, automatic updates wait instead of failing halfway, and `notify.command` still tells you about it.
