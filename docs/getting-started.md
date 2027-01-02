# Getting started with Scout

A one-page guide for people who don't code. For the terminal install and Linux, see the
[README](../README.md#without-the-app-or-on-linux).

**What Scout does.** Several times a day, Scout reads the work tools you choose, such as email, calendar and Slack. It
checks them against each other and keeps a short list of what needs you, with notes on your people and projects. When
two sources disagree, it shows you both and asks.

## Before you start

- A Mac with macOS 15.7 or later. To check, choose **About This Mac** in the Apple menu. If yours is older, update macOS
  first: Scout won't open on it. On a work Mac, you may need your IT team for step 3, which can install Apple's
  developer tools.
- A paid Claude plan. Max is recommended, because Scout uses your plan every time it runs: about eight times on a
  weekday, plus a few extra runs when its budget allows.
- Your tools, connected to Claude. Go to [claude.ai/settings/connectors](https://claude.ai/settings/connectors), sign
  in, and connect the ones you use. If you use Slack, connect it: Scout can then send you a short summary there. If your
  Claude account is your company's, whoever manages it may have to allow a tool before you can connect it.

## Set it up

1. **Get the app.** [Download Scout](https://github.com/Raven-Scout/Scout/releases/latest/download/Scout.dmg), open the
   file, drag **Scout** into **Applications**, then open it from there. If macOS says Scout was downloaded from the
   internet and asks whether to open it, choose **Open**.
2. **Welcome.** Scout suggests a new folder called `Scout` for its notes. Keep it and choose **Continue**.
3. **Check this Mac.** Scout runs on Claude Code, a program from Anthropic. Next to anything without a tick, press its
   button: **Install in Terminal…**, **Sign in…** or **Install…**. If macOS asks whether Scout may control Terminal,
   allow it. **Install…** gets Apple's free developer tools, which can take a while; Scout waits for them. When all three
   have a tick (press **Re-check** if one doesn't change), choose **Install engine**, wait for it to finish, and choose
   **Continue**.
4. **A first look.** This one is optional: choose **Continue** to skip it. To see what Scout can find in your recent
   Claude Code sessions, code projects and notes, tick **Let Scout read these on this Mac** and choose **Show what Scout
   finds**. The list goes to Claude only if you choose **Send these to Claude**, or leave **Start my Scout folder with
   this list** ticked: Claude then gets it when Scout first runs.
5. **About you.** Enter your name and email and check the time zone. Leave the spending limits as they are: they're
   Scout's own estimates, there to stop it using too much of your plan.
6. **Connectors.** Untick anything Scout shouldn't read. If a tool says "Not connected yet", choose **Connect your
   tools…**, turn it on in your browser, then come back: Scout looks again. If Slack is ticked, Scout asks for your
   Slack member ID: in Slack, open your profile, choose **⋮**, then **Copy member ID**. Choose **Create Scout folder**,
   then **Continue**.
7. **Done.** Choose **Run your first briefing now**, then **Open Scout**. The briefing works in the background.

The first briefing can take a while. When it's done, your list is under **Action Items**.

**If macOS says a background item was added,** that's the schedule that starts Scout's runs. Leave it on.

**If a button in step 3 doesn't open Terminal,** open the Terminal app yourself (press ⌘ and Space, then type
Terminal). Paste the first line, press Return and wait for it to finish. Then paste the second, which opens your
browser to sign in.

```bash
curl -fsSL https://claude.ai/install.sh | bash
```

```bash
~/.local/bin/claude auth login
```

These are the commands the buttons run. Then go back to Scout.

## Day to day

- **Read your list.** Open Scout and choose **Action Items**. A new list is written at 8:00 on weekdays and 8:30 at
  weekends. On weekdays it is updated until about 7 in the evening.
- **Clear it.** Mark an item done, snooze it, or add a comment if Scout got something wrong. It reads your comments and
  learns from them.
- **Look something up.** **Knowledge Base** holds Scout's notes on people, projects and decisions, with their sources.
- **Keep your Mac awake if you can.** Scout can't run while your Mac sleeps. It catches up on a missed morning briefing
  if the Mac wakes within about four hours.

## What it can see, and who sees it

Scout reads only the tools you connected and left ticked. Its notes stay in the Scout folder on your Mac. To do its
work, it sends what it reads to Claude under your own account. Nothing goes to the people who make Scout. The
[privacy policy](../PRIVACY.md) has the details.

## If something's wrong

- **Setup stopped with a red message.** Most often the internet connection dropped, or a company network blocked a
  download. Check the connection and choose **Retry**. It carries on where it stopped.
- **Claude says your account can't use Claude Code.** Scout needs a paid Claude plan. If you have one, open **Settings ▸
  Engine**, choose **Sign in to Claude again** and use that account. If the account is your company's, ask whoever manages
  it to allow Claude Code.
- **The first briefing never appeared.** Open **Today**, which says whether the run is still working, finished or failed,
  and why.
- **Scout has gone quiet.** Most often your Claude sign-in has expired. Open **Settings ▸ Engine** and choose **Sign in
  to Claude again**.
- **A tool stopped working.** Reconnect it at
  [claude.ai/settings/connectors](https://claude.ai/settings/connectors).
- **Runs are skipped or paused.** You've reached Scout's daily budget or your Claude plan's limit. **Today** says which.
  Paused runs start again by themselves, and you can change the budget in **Settings ▸ Runs**.
- **Still stuck?** Ask in [Q&A](https://github.com/Raven-Scout/Scout/discussions/categories/q-a). It's public, so leave
  out names and anything private.

## Backing up, or a new computer

Your notes are only on your Mac. [Back up Scout, or move it](moving-computers.md) shows how to save them to one file,
and how to set Scout up from it on another computer.

## Stopping Scout

Quitting the app doesn't stop the scheduled runs. To stop one kind of run, open **Schedules**, select it, open **More**
and choose **Delete schedule**. Scout can still start an extra evening-review or research run now and then, so to be sure
nothing runs, stop everything as below.

To stop everything, quit Scout, move it to the Trash, then paste these lines into Terminal. Your notes stay in the Scout folder
until you delete it.

```bash
launchctl bootout gui/$UID/com.scout.schedule-tick
launchctl bootout gui/$UID/com.scout.heartbeat
rm -f ~/Library/LaunchAgents/com.scout.schedule-tick.plist ~/Library/LaunchAgents/com.scout.heartbeat.plist
```
