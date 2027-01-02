# Scout on Windows, through WSL 2

Scout has no Windows version. Its engine does run on Linux, and Windows can run Linux inside it: that is WSL 2 (Windows
Subsystem for Linux). This page sets Scout up there.

**Nobody has used this day to day on a Windows computer yet.** GitHub's Windows machines install Scout in WSL 2, and
check that its schedule keeps going with every window closed and that the sandbox hides Windows from it. Signing in,
sleep and restart are untested. If something here is wrong, [tell us](https://github.com/Raven-Scout/Scout/issues).

## What you get, and what you don't

- Briefings, catch-ups, research, notes and action items work as on Linux. The results are Markdown files, and the daily
  summary comes by Slack or Telegram.
- There is no Scout app. The app is for the Mac only.
- There are no desktop alerts.
- Scheduled runs happen only while Windows is on, awake, signed in, and WSL is running (step 5).
- Scheduled runs aren't sandboxed until you turn the sandbox on (step 6). Lab experiments don't run.

## Set it up

You need Windows 11, or Windows 10 with WSL 2, and a paid Claude plan.

**1. Install WSL with a Linux of its own for Scout.** In PowerShell:

```powershell
wsl --install -d Ubuntu
wsl --list --verbose
```

Restart if it asks, then choose a Linux user name and password. The second command must say `VERSION 2`.

**2. Close the doors to Windows.** By default, everything in WSL can read and change your Windows files under `/mnt/c`
and start Windows programs. Scout's scheduled runs need neither. In the Ubuntu window, run `sudo nano /etc/wsl.conf` and
make the file say:

```ini
[boot]
systemd=true

[interop]
enabled=false
appendWindowsPath=false

[automount]
enabled=false
```

If the file has a `[user]` part, keep it. Then run `wsl --shutdown` in PowerShell and open Ubuntu again. In Ubuntu, `ls
/mnt/c` should now show nothing, and `/mnt/c/Windows/System32/cmd.exe` should not be found. These settings hold for
everything in this Ubuntu. If you use it for other work, install a second Linux for Scout instead.

**3. Install what Scout needs.** In Ubuntu:

```bash
sudo apt update && sudo apt install -y git curl cron ripgrep bubblewrap
sudo systemctl enable --now cron
curl -fsSL https://claude.ai/install.sh | bash
```

Open a new Ubuntu window, run `claude`, and sign in. It can't open your Windows browser now, so copy the link it shows
into the browser and paste the code back.

**4. Install Scout.** In Ubuntu:

```bash
curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | bash
```

Keep the folder it suggests, `~/Scout`. A folder on a Windows drive has no file permissions, the sandbox can't protect
it, and it is slow.

**5. Keep WSL running.** Windows stops WSL seconds after its last window closes, and
[Microsoft says](https://learn.microsoft.com/windows/wsl/systemd) that background services such as cron don't keep it
alive. So start one small program with Windows. Press Windows+R, enter `shell:startup`, and in the folder that opens make
a text file called `scout-wsl.vbs` that holds this one line:

```vbscript
CreateObject("WScript.Shell").Run "wsl.exe -d Ubuntu --exec sleep infinity", 0, False
```

Use the name `wsl --list` shows if it isn't `Ubuntu`. Double-click the file to start it now. It starts by itself each time
you sign in to Windows. To undo this, delete the file.

**6. Turn the sandbox on.** In Ubuntu:

```bash
scoutctl sandbox linux-view on
scoutctl bootstrap doctor
```

With it on, a scheduled run sees only its own part of the Linux disk: not `/mnt/c`, and not the socket through which WSL
starts Windows programs.

## Check that it works

Close every Ubuntu window and wait ten minutes. Then open Ubuntu and run this at once:

```bash
date; date -r ~/Scout/.scout-state/schedule-tick-seen.json; uptime -p
```

Scout checks its schedule every five minutes. The second time should be less than five minutes before the first, and
`up` should say ten minutes or more. If it says less, WSL stopped while the windows were closed.

## Reading your notes from Windows

In File Explorer or Obsidian, open `\\wsl.localhost\Ubuntu\home\<your Linux name>\Scout`. Editing there is fine. Obsidian
may not notice Scout's changes until you open the note again.

## If something is off

- **No runs while the windows are closed:** `wsl --list --verbose` in PowerShell must say `Running`. If not, start
  `scout-wsl.vbs` again.
- **`scoutctl bootstrap doctor` says the cron service isn't running:** check that `/etc/wsl.conf` has `systemd=true`, run
  `wsl --shutdown`, and open Ubuntu again.
- **The clock is wrong after sleep:** run `sudo hwclock -s` in Ubuntu.
- **"Scout doesn't run on Windows itself":** the installer was started in Git Bash. Start it in Ubuntu.
