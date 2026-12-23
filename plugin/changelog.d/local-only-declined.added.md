- **`/scout-update` remembers a "no" to keeping a trading folder on this computer** (#508;
  `engine/scout/scripts/privacy_migrate.py`, `commands/scout-update.md`).
  `scoutctl bootstrap privacy-migrate --decline-local-only '<path>'` records it in
  `scout-config.yaml → privacy.local_only_declined`, and the path isn't proposed again. It only stops the question:
  the path isn't local-only, `repo link` and `repo sync` still ask before uploading it, and the consent hosts read
  still lists it. Only a current proposal can be declined, and a scheduled run can't write the key.
  `scoutctl kb policy` shows the list to the owner.
