- **Evals for questions, commands and run health** (`engine/tests/eval/`, #196). Ten new scenarios: five knowledge
  questions on the fixture vault with a limit on tool calls, scout-ask from a code repository (where it should answer
  from the vault, and where it should stay out), `/scout-work`, `/scout-plan`, and how a run's wrap reports Scout's own
  health. A new `mode: conversation` runs the plugin's skills and commands as an interactive session with scripted
  user turns. The scoring is tested on written sessions; no model has run the scenarios yet, so the limits are
  provisional.
