- **`install-venv.sh --if-stale` upgrades a package older than the engine accepts**
  (`scripts/install-venv.sh`, `commands/scout-update.md`). It compares each
  declared `>=` and `<` bound with the installed version, not only whether the package is there.
