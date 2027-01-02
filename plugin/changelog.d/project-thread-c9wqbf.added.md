- **Turn a tool on or off after setup** (`engine/scout/scripts/shipped_connector_ops.py`): `scoutctl connectors setup`
  now lists Slack, Gmail, GitHub and the other tools Scout ships with, and `scoutctl connectors enable KEY` and
  `disable KEY` change one. Before, it meant editing `scout-config.yaml` and running `/scout-update`.
