---
name: scout-setup
description: Retired — points you to Scout.app or `scoutctl setup`. Setup now happens in the Mac app or in a terminal.
---

# /scout-setup has retired

Setup now happens in **Scout.app** (macOS) or with **`scoutctl setup`** in a terminal. This command only tells the user where to go. It installs nothing: a Claude Code shell has no terminal to ask setup's questions on.

## Step 0: Pre-flight

```bash
bash <<'EOF'
set -e
grep -q '"managed_by": "scout-app"' "$HOME/.local/state/scout/engine.json" 2>/dev/null && echo "APP_MANAGED" && exit 0
test -f "$HOME/Scout/.scout-state/install-incomplete" && echo "INSTALL_INCOMPLETE" && exit 0
test -f "$HOME/Scout/scout-config.yaml" && echo "VAULT_EXISTS" && exit 0
test -d "$HOME/Scout/.scout-state" && echo "VAULT_EXISTS" && exit 0
ls "$HOME/Library/LaunchAgents/com.scout."*.plist 2>/dev/null && echo "ORPHAN_JOBS" && exit 0
echo "FRESH"
EOF
```

Then tell the user, by the last line of output:

- `APP_MANAGED`: "Scout.app manages this install. Open Scout.app to set Scout up or change your setup."
- `VAULT_EXISTS`: "Your Scout folder is already set up at `~/Scout/`. To update, run `/scout-update`. To start over, see the manual reset below." Show the [Manual Reset](#manual-reset) snippet only if they ask for it.
- `FRESH` or `INSTALL_INCOMPLETE`:
  - on macOS: "Download Scout.app from https://raven-scout.github.io/Scout/ and open it: it does the whole setup. Or, in a terminal, run `scoutctl setup`, or the one-line installer below if `scoutctl` isn't found."
  - on Linux: "In a terminal, run the one-line installer below. It is safe to run again, and it picks up an interrupted install."

  ```
  curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
  ```
- `ORPHAN_JOBS`: "Found Scout's scheduled jobs but no Scout folder, a half-reset state. Run this to clean up, then set Scout up again:" and show the [Manual Reset](#manual-reset) snippet.

## Manual Reset

This wipes Scout entirely. Show it; never run it for the user.

```bash
# macOS
for plist in ~/Library/LaunchAgents/com.scout.*.plist; do
  launchctl bootout "gui/$(id -u)" "$plist" 2>/dev/null
  rm -f "$plist"
done

# Linux
crontab -l | sed '/# >>> scout-managed >>>/,/# <<< scout-managed <<</d' | crontab -

# Both: this deletes your Scout folder, with every note and its history
rm -rf ~/Scout
```
