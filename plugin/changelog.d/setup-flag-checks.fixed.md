- **`scoutctl setup` checks its flags before it writes anything** (`engine/scout/setup_wizard.py`). `--timezone Berlin`
  was saved and then ignored, and so was a name in `--connectors` that Scout doesn't know (`Slack`, `google-calendar`),
  so that tool was never read. `--max-budget '$5'` stopped the install halfway. Setup now says what is wrong and lists
  the connector names. The session budget question also asks again for `1e1` or `inf`, which used to end setup and
  lose your answers.
