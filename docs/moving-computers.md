# Back up Scout, or move it to a new computer

One command writes your whole Scout folder to a file and checks it. Another turns that file back into a working Scout
on an empty computer. Both run in a terminal, on a Mac or on Linux, and a backup made on one can be restored on the
other.

## Back up

```bash
scoutctl backup create
```

This writes `scout-backup-<date and time>.tar.gz` in your home folder. To put it somewhere else, name the file:
`scoutctl backup create /Volumes/MyDisk/scout.tar.gz`. It reads the finished file back before it says it is done. It
waits for nothing: if a run is going, it says so, and you try again a few minutes later.

**Keep the file safe.** It holds every private note and isn't encrypted. Put it on a disk you encrypt, and delete
copies you no longer need. `scoutctl backup check FILE` says whether a file you kept is still whole.

| In the file | Not in the file |
|---|---|
| Your notes, action items, meetings and inbox, with edits not committed yet | Keys and passwords: `.mcp.json`, `.env` files, `~/.scout-secrets`, the keychain |
| The history of your notes (git), every branch | Your sign-ins to Claude, GitHub and other tools |
| Your settings, schedule and event triggers | Links to Agnes and to your own agents' copies: they belong to one computer |
| Scout's logs, so run history and spending carry on | Caches, and an experiment's checkpoints: they can be made again |

The command lists what it left out of your folder. Four things to know:

- **A key you wrote in a note is in the file**, because the note is. The command names files that look like they hold
  one, in their name or in their text.
- **An old commit can hold a key** even when the file is gone. The command then stops and lets you choose: leave the
  history out (`--without-history`), or keep it as it is (`--keys-in-history`).
- **Files you keep out of git yourself** (`.git/info/exclude`) stay out of it after a restore. With
  `--without-history` that list isn't in the file, and the command says so.
- **A git repository inside your Scout folder** comes without its own history. Its files are there.

## Move to a new computer

1. **Stop Scout on the old computer**, so it doesn't change anything after the backup and the two never run at once.
   Quit the Scout app, then in a terminal:

   ```bash
   # Mac
   launchctl bootout gui/$UID/com.scout.schedule-tick
   launchctl bootout gui/$UID/com.scout.heartbeat
   rm -f ~/Library/LaunchAgents/com.scout.schedule-tick.plist ~/Library/LaunchAgents/com.scout.heartbeat.plist
   ```

   ```bash
   # Linux
   jobs=$(crontab -l) && printf '%s\n' "$jobs" | sed '/# >>> scout-managed >>>/,/# <<< scout-managed <<</d' | crontab -
   ```

2. **Back up**: `scoutctl backup create`.

3. **Copy the file to the new computer** with a USB disk, AirDrop or `scp`. Avoid email and shared folders.

4. **Install Claude Code on the new computer and sign in**:

   ```bash
   curl -fsSL https://claude.ai/install.sh | bash
   ~/.local/bin/claude auth login
   ```

5. **Install Scout from your backup.** Use your file's name in place of the one at the end:

   ```bash
   curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash -s -- --restore ~/Downloads/scout-backup.tar.gz
   ```

   It installs Scout, puts your folder back at `~/Scout`, sets up the scheduled runs and lists what to sign in to
   again.

6. **Go through that list**, then check that everything works:

   ```bash
   scoutctl bootstrap doctor
   ```

7. **On a Mac, get the app** if you use it: [download Scout](https://github.com/Raven-Scout/Scout/releases/latest/download/Scout.dmg)
   and open it. It finds the folder you restored.

Keep the old computer's Scout folder until the new one has done a few runs. Your own limits for runs, and which model
providers may read your notes, are not carried over: the list says so when you had set them.

## If Scout is already on the new computer

A restore never writes into a folder that holds something. If `~/Scout` is there from setting Scout up afresh, move it
away first, then restore:

```bash
mv ~/Scout ~/Scout-new
scoutctl backup restore ~/Downloads/scout-backup.tar.gz
```

If `scoutctl` isn't found, use `~/.local/bin/scoutctl`.

## Try a backup without touching anything

Restore it to another folder. While Scout runs from your usual folder, the scheduled runs stay with that one:

```bash
scoutctl backup restore scout-backup.tar.gz --vault ~/Scout-trial
```

Delete `~/Scout-trial` when you have looked.

## If something goes wrong

- **"cut short" or "damaged"**: the copy didn't finish or the disk changed it. Copy the file again. Nothing was
  restored.
- **"made by Scout X, and this is Y"**: the new computer has an older Scout. Update it, then restore.
- **"Your notes are all there, but the last step failed"**: put right what it names, then run the command it shows.
- **No Scout at hand?** The file is an ordinary `.tar.gz`. `tar -xzf FILE` gives you your notes in `vault/`, and
  `git clone history.bundle` gives you their history.

Restore only a backup you made yourself. It carries settings and scripts that Scout runs.
