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
- `VAULT_EXISTS`: "Your Scout folder is already set up at `~/Scout/`. To update, run `/scout-update`. To stop it for a while, run `scoutctl pause` in a terminal. To remove it or start over, see below." Show the [Uninstall](#uninstall) section only if they ask for it.
- `FRESH` or `INSTALL_INCOMPLETE`:
  - on macOS: "Download Scout.app from https://raven-scout.github.io/Scout/ and open it: it does the whole setup. Or, in a terminal, run `scoutctl setup`, or the one-line installer below if `scoutctl` isn't found."
  - on Linux: "In a terminal, run the one-line installer below. It is safe to run again, and it picks up an interrupted install."

  ```
  curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
  ```
- `ORPHAN_JOBS`: "Found Scout's scheduled jobs but no Scout folder, a half-reset state. Run this to clean up, then set Scout up again:" and show the [Uninstall](#uninstall) section.

## Uninstall

Show this; never run it for the user. It lists what it will remove, asks first, and keeps the Scout folder with every note:

```bash
scoutctl uninstall
```

To start over with an empty Scout, the user then moves or renames their old Scout folder themselves and sets Scout up again.

If `scoutctl` isn't found, this stops the scheduled jobs and touches nothing else:

```bash
# macOS
for plist in ~/Library/LaunchAgents/com.scout.*.plist; do
  launchctl bootout "gui/$(id -u)" "$plist" 2>/dev/null
  rm -f "$plist"
done

# Linux
crontab -l | sed '/# >>> scout-managed >>>/,/# <<< scout-managed <<</d' | crontab -
```
