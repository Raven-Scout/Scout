- **The vault's git store is now maintained about once a week, on its own** (#923). The schedule tick starts
  `scoutctl vault maintenance --scheduled` in the background: a plain git job, with no session and no tokens. It
  starts only on a tick with no slot due, none in the next half hour and no run in progress, and never two at
  once. A run in progress means "later", not a failure. A failed or timed-out one is retried a day later, then
  less often, and `scoutctl bootstrap doctor` gives the reason until a good run clears it; each scheduled run's
  output goes to `.scout-logs/vault-maintenance.log`. Switch it off or change the interval under
  `vault_maintenance:` in `scout-config.yaml` (`enabled`, `interval_days`, default 7). The command run by hand
  is unchanged.
- **`scoutctl vault maintenance` is stricter about which repository it works on and what it prints** (#923). It
  now refuses unless the vault's folder is the top of the repository git finds: under a parent folder with a `:`
  in its name, a vault with no repository of its own was treated as the repository around it. A message of git's
  that names a `file://` URL, a `~/…` path or a `../…` path is no longer repeated in the output.
