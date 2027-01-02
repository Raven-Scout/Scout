# Privacy Policy

**Last updated: [RELEASE DATE]**

This Privacy Policy explains how the **Scout** project ("Scout", "we", "us", or "the
project" — the maintainers who publish the [Raven Scout](https://github.com/Raven-Scout)
repositories) handles information. It covers the Scout Claude Code plugin and the companion
apps for macOS, iOS, and Android, as well as this project's website.

## The short version

**Scout is local-first. Unless you choose to share a small weekly count, the plugin and apps
send us nothing.** There is no Scout account and no Scout server. The plugin runs as scheduled
[Claude Code](https://claude.com/claude-code) sessions on *your own* computer, and everything
it produces — your knowledge base, action items, logs, and configuration — is written to
files on *your* machine (by default, the `~/Scout/` folder) and to *your* own git history.
Your notes, messages and files never reach us, because there is nowhere for them to go.

**The one thing you can choose to share** is a count, once a week, that this copy of Scout is in
use. It is off unless you turn it on, and it holds two things: a random ID made for the purpose,
and Scout's version. See ["The optional usage count"](#the-optional-usage-count), which shows the
whole message.

There are two things we can count without it, both from totals GitHub already shows for every file on
our GitHub Releases page: how many times it has been downloaded. Scout's one-command
installer downloads a small version file, so that file's total tells us roughly how many
times the installer has run. The Mac app downloads its update feed and its updates from
there, so those totals tell us roughly how many copies of the app are in use. They are
numbers and nothing more: no IP address, no identity, nothing about you or your machine. See
["The installer's version check"](#the-installers-version-check), which also says how to
turn it off, and the Mac app's updates under ["Scout for macOS"](#scout-for-macos).

This website also counts its page views, anonymously and without cookies, so we know how often
it's read. That count is separate from the plugin and the apps. See
["This website"](#this-website).

Because we never receive your notes, messages or files, there is nothing of yours for us to sell,
share, mine, or lose. The honest privacy story for Scout is one of **architecture, not promises**: the data stays
where you are.

## Who is responsible

Scout is an independent, unincorporated open-source project maintained by the Raven Scout
contributors. We are not a registered company and we do not operate any hosted service.
For data-protection purposes, **you are the controller of your own data** — Scout is a tool
you run on your own infrastructure, under your own accounts. We are neither a controller nor
a processor of that data, because it is never transmitted to us. The exceptions are the optional
usage count and this website's page views, which we decide on and describe below.

## What each part of Scout does with data

### The Scout plugin (the engine)

The plugin runs inside Claude Code on your machine. It reads from the tools *you* connect —
for example Slack, Gmail, Google Calendar, Linear, GitHub, and meeting transcripts — using
*your own* credentials and connector authorizations, and it writes the results to local files
in your Scout vault (`~/Scout/` by default). The one exception is `scoutctl try`, which reads
files on your machine before you connect anything: see "Trying Scout before you connect anything"
below.

To do its work, the plugin sends relevant content to **Claude (Anthropic)** for processing —
this is inherent to how Claude Code works, and it happens under *your own* Claude Code / API
configuration, governed by Anthropic's terms and privacy policy, not ours. It also reads from,
and may write back to, the third-party tools you connect, each governed by that provider's own
terms. **We do not see, intercept, or receive any of this data.** See
["The data Scout reads from your tools"](#the-data-scout-reads-from-your-tools) below.

### Scout for macOS

The macOS app is a native interface over the files the plugin produces. It reads and writes
the `~/Scout/` folder on your Mac and runs local commands (`scoutctl`, `launchctl`, `git`) to
manage your schedule and action items. It does not contain analytics or crash reporting, does
not create any account, and does not send your data to us or to any third party. If you turn on
[the optional usage count](#the-optional-usage-count), the engine sends it, not the app.

**Updates.** While it's running, the app checks for new versions of itself about once an hour
by fetching a release feed from the project's GitHub repository, and downloads signed updates
from there. This is an ordinary web request: GitHub can see your IP address and the app's
version, as it would for any download. The app does not send usage data or a system profile
with it. Setting up the engine also downloads the tools it needs, such as `uv`, from their
public sources.

As with the installer's version file, what we can see is the running total GitHub publishes
for each release file. The feed's total is how many update checks were made while that release
was the newest, and an update's total is roughly how many copies of the app installed it. We
use those totals to estimate how many copies of the app are in use. They are single numbers
with no IP address, account, device or vault information in them, and the app adds nothing to
these requests for us to count.

### Optional sharing with your team

Scout can upload a snapshot of the folders and notes *you choose* to a hosted repository that you
or your organization run, so that colleagues and their AI assistants can read them. This is
**off unless you set it up**. Notes marked private or local-only are not uploaded, and you can
preview exactly what would be uploaded before anything is. That repository is operated by you or
your organization, under its own terms, not by us. We never receive this data.

### Other copies and connections you can set up

These are **off unless you set them up**, and none of them sends anything to us:

- **A private copy of your whole vault on Agnes** (`scoutctl repo link`). It holds your notes, **the ones marked
  private included**, and leaves out local-only folders and Scout's own working files. `scoutctl repo preview`
  shows what would go before you link it.
- **A copy for an agent you name**, in a private GitHub repository you choose. It holds private notes only if you
  allow that agent to see them, and never local-only folders.
- **A server on your own computer or host** that lets an agent such as Claude Duet read your notes. What the agent
  asks for goes to that agent's provider. An agent you have marked as fully your own can also read private notes
  and local-only folders, except the ones you exclude.
- **Run summaries by Slack or Telegram**, sent through your own account or bot.

### Scout for iOS

The iOS app reads a Scout vault folder that you select on your device — in practice, the vault
inside your own iCloud Drive / Obsidian folder — using a security-scoped bookmark that stays on
your device. Edits you make (marking items done, comments) are written back to the markdown
files and sync between *your* devices via *your* iCloud, which is governed by Apple's terms.
Notifications are generated locally on the device. The app has no Scout account and sends no
data to us.

### Scout for Android

The Android app reads your Scout action items and can capture device notifications to feed your
phone's activity back into Scout. Specifically:

- **Notification capture** uses Android's `NotificationListenerService`. When you enable it,
  the app stores captured notifications in a **local database on your phone** and forwards them
  over your **local network** to a bridge running on *your own* Mac, authenticated with a
  pairing secret. From there they are written into your Scout vault. This data goes **only to
  your own paired computer** — never to us or to any third-party server. Because notification
  content can be sensitive, this capture is something you turn on deliberately, and you can turn
  it off at any time in your system settings.
- **The app does not read SMS messages or health data.** Those capabilities are not part of the
  current version.
- **Push notifications (FCM) are dormant** and disabled unless you supply your own Firebase
  configuration. In the default build, no push token is registered with Google.
- The app requests network access solely to reach the bridge on your local network.

### The data Scout reads from your tools

This is the most important thing to understand: **Scout's entire purpose is to read your work
data and reason over it.** When it runs, it sends relevant content from the tools you connect to
**Claude (Anthropic)** so the model can cross-check and summarize it, and it reads from (and may
update) those connected tools. (`scoutctl try` can do this before you connect a tool: see the end of
this section.) All of this happens:

- on your machine,
- under *your own* accounts, API keys, and connector authorizations, and
- subject to the privacy policies of **Anthropic** and of each tool you connect (e.g. Slack,
  Google, GitHub, Linear).

We are not a party to any of it. To understand how your data is handled there, see
[Anthropic's Privacy Policy](https://www.anthropic.com/legal/privacy) and the privacy policy of
each service you connect.

**Trying Scout before you connect anything.** `scoutctl try` needs no connectors. It reads files
already on your machine, writes a starter `~/Scout` folder and, unless you pass `--local-only`, sends
short snippets to Claude for a first briefing. The installer runs it on a first install at a terminal,
with no installer options, shows you what it found on this machine, and asks before sending anything to
Claude. If you run
`scoutctl try` yourself, it tells you it is about to send and does not ask.
The setup in Scout.app offers the same look as an optional step. It reads nothing until you tick a box, then shows
the list and every snippet, and sends them to Claude at that step only if you press the button that says so. A second
box puts the list in the Scout folder that setup makes. Scout's runs read that folder, so Claude gets the list at the
first run, even if you didn't send it in setup. That box starts ticked only if Claude has already written a briefing
from the list.

- **What it reads.** Your Claude Code sessions from the last 14 days (or `--days`): the start of what you
  typed, and the end of each session, to see whether it stopped on a question. Git repositories with a commit
  in the last 30 days that those sessions ran in, or that sit up to two levels deep in the folders `code`,
  `src`, `projects`, `dev`, `Developer`, `GitHub`, `repos` and `work` in your home folder: branch names,
  commit subjects, TODO lines you added, and files such as `TODO.md`. Markdown notes in your `notes` and
  `Documents/Notes` folders and in the Obsidian vaults registered on this Mac, wherever they are, except
  hidden folders, `archive`, `templates` and `node_modules` folders, and Scout's own. It reads only notes
  changed in the last 60 days. Claude's own memory files (`~/.claude/CLAUDE.md` and each project's `memory`
  folder). Notes in a folder named Private, or marked `private: true` at the top of the note, are left out. So
  is code in such a folder, but Claude Code sessions that ran there are still read.
- **What it sends.** Up to 80 snippets of up to 200 characters each, with the name of the project each
  came from, what kind of item it is and its age. They go to Claude through your own Claude Code
  login, as scheduled runs do, so the same Anthropic terms apply and nothing reaches us.
- **What it removes first.** Your home folder path, your account name (unless it is under three
  letters or a common word such as `admin` or `dev`), and what it recognises as passwords, keys,
  tokens, email addresses and phone, card and social security numbers. It recognises these by their
  pattern, so it can miss some. It does not remove other people's names, client names or anything else
  you wrote.
- **What it keeps.** What it found is saved in `~/Scout` on this machine: the briefing, and up to 10
  redacted snippets for each project with the file, branch or session each came from, including snippets it
  did not send. A file in that folder, `.scout-try.json`, also keeps what Claude wrote about each project.
  Running it again adds and updates files but never deletes one, so text you have since deleted or made
  private can still be in them. Files you have edited are left as they are. If you go on to set Scout up,
  they become part of that folder's local git history.
- **How to limit it.** `--dry-run` prints the exact text Scout would send, without sending it or
  writing anything. (Claude Code adds its own instructions to what it sends.) With `--local-only`,
  Scout sends nothing. To install without running it: `curl -fsSL
  https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | SCOUT_SKIP_TRY=1 bash`.

### The optional usage count

Scout is an open-source project, and we can't see who uses it. If you'd like to help, Scout can tell us once
a week that this copy is in use. **It is off unless you turn it on.** You are asked once: by the
installer's setup at a terminal, or by the Mac app, on the last step of its setup or, if you set Scout up
before, on its Today page. The answer is no unless you say yes, and Scout remembers it. An upgrade never
turns it on, and an install without questions leaves it off.

This is the whole message:

```json
{
  "api_key": "phc_w32gYfKcEpFCFsKvtYG48CQA7kauyZUaSafK38rbGHKj",
  "event": "scout_active_week",
  "distinct_id": "1f0c7c1e-5d0b-4c39-9a55-0d3f6a1b2c4d",
  "properties": {
    "version": "0.20.0",
    "$process_person_profile": false,
    "$geoip_disable": true
  }
}
```

- **`distinct_id`** is a random ID, made on your computer when you turn the count on. It isn't
  derived from your computer, your accounts or your vault.
- **`version`** is the version of Scout.
- The other lines are the same for everyone: the project's public key, the name of the count, and
  two settings that tell the service to keep no profile for the ID and to look up no location.

It never includes your name, your email, your notes, which tools you connect, what Scout did or how
often it ran. To see it on your own computer, run `scoutctl telemetry status`, or open "See exactly what
is sent" under the switch in the Mac app. Neither sends anything.

- **Turn it on:** `scoutctl telemetry on`, or the switch in the Mac app's Settings, under General.
- **Turn it off:** `scoutctl telemetry off`, or the same switch, which also deletes the ID. Turning it on
  again makes a new one.
- **`DO_NOT_TRACK=1`:** where it is set, neither setup nor the app asks. While your shell's startup files (such as
  `~/.zshrc`) export it, Scout doesn't send.

The message goes to [PostHog](https://posthog.com/privacy), the service that counts this website's
page views, on its servers in the **United States** (`us.i.posthog.com`). Like any web request, it
arrives from your IP address. The project is set to discard that address before the event is stored.
PostHog keeps the events for **one year** and then deletes them in a monthly cleanup, so an event can
stay up to about two months longer.

The ID lets us see that the same copy was in use in more than one week, so data-protection law treats
it as **pseudonymous** personal data. Our reason for handling it is your consent, which you can take
back at any time by turning the count off. To have past counts deleted, send us the ID that
`scoutctl telemetry status` shows before you turn it off.

### The installer's version check

When you run Scout's one-command installer (`install.sh`), it downloads one small public file,
`scout-release.json`, from the latest release on
[github.com/Raven-Scout/Scout/releases](https://github.com/Raven-Scout/Scout/releases). The
file names the current version, and the installer uses it to tell you if the copy it just
installed is behind the latest release.

The installer adds nothing to that download: no identifier, no cookie, no query string, and
nothing about your vault or your machine. Like any download, the request goes to GitHub, which
can see your IP address and the version of `curl` making it. That is governed by
[GitHub's Privacy Statement](https://docs.github.com/site-policy/privacy-policies/github-privacy-statement),
not by us, and we have no access to it.

What we can see is the running total that GitHub publishes for every release file: how many
times it has been downloaded. For this file, that total is roughly how many times the installer
has run, re-runs to upgrade included. It is a single number with no IP address, account, device
or vault information in it, and the check sends us nothing else. (GitHub shows the maintainers of
any public project similar totals, such as how often the repository is viewed and cloned.)

The check is best effort: if GitHub doesn't answer within a few seconds, the installer says so and
carries on. Scout.app and Claude Code's own plugin updates don't download this file. To skip the
check, set `SCOUT_NO_RELEASE_CHECK=1` (or the general-purpose `DO_NOT_TRACK=1`) for the installer.
Put it on `bash`, not on `curl`:

```bash
curl -fsSL https://raw.githubusercontent.com/Raven-Scout/Scout/main/install.sh | SCOUT_NO_RELEASE_CHECK=1 bash
```

The install works the same without the check.

## This website

Our website (`raven-scout.github.io`) is a static informational site hosted on **GitHub Pages**.
It does **not** use cookies, tracking pixels, advertising, third-party scripts, or third-party
fonts — fonts, styles and scripts are served from the site itself. The only thing it saves in
your browser is your light or dark theme, if you pick one.

To learn how often the site is visited and how people move through it, each page you open sends
two anonymous events to [PostHog](https://posthog.com/privacy), the analytics service we use: one
when the page loads and one when you leave it. That is the site's only request to anyone other
than GitHub. Each event holds:

- the page's address, without any query string or `#` part, and any `utm_` campaign tags in
  the link you followed;
- the domain of the site that linked you here, if any (never the full address);
- the page's title, your screen's width, and your browser's user-agent string (its name and
  version, as every browser sends to every site).
- the name of your browser and of your operating system, and whether you're on a computer,
  phone or tablet, worked out from that string in your browser (names only, no version numbers).
  Unlike the user-agent string, these three are kept with the counts.

The site stores nothing in your browser for this and sends no identifier of its own. To count
visitors without one, PostHog's server mixes your IP address, your browser's user-agent string
and the site's domain with a secret made fresh for each calendar day, and turns them into a
visitor code and a visit (session) code (a one-way hash). In the same step, before anything is
stored, it deletes your IP address and user-agent string, so the counts we can see contain
neither. We also tell PostHog not to look up a location from your IP address. This lets us count
unique visitors in a day and see which pages one visit went through and for how long, but not
recognise you when you come back on another day.

PostHog deletes each day's secret a few days later (it keeps it briefly to accept late-arriving
events). Until then, someone holding that secret together with your IP address and browser could
in principle work out which code is yours, so data-protection law treats the code as
**pseudonymous** personal data rather than anonymous data. After the secret is deleted, nobody
can link the code to you.

For these website counts we (the Raven Scout project) decide what is collected, and PostHog
processes it for us on its servers in the **United States** (`us.i.posthog.com`). PostHog keeps
the events for **one year**, the retention period of the plan we use, and then deletes them. Our
reason for counting is our legitimate interest in knowing how the site is used, kept to the
minimum above.

It uses no cookie and no fingerprinting script. If your browser sends a **Do Not Track** or
**Global Privacy Control** signal, the site sends nothing at all.

As with any website, the host (GitHub) may automatically log technical request data such as IP
addresses to operate and secure the service. That processing is performed by GitHub under
[GitHub's Privacy Statement](https://docs.github.com/site-policy/privacy-policies/github-privacy-statement),
not by us, and we do not access or retain it.

## Your rights (GDPR, UK GDPR, CCPA/CPRA, and similar laws)

Privacy laws such as the EU/UK GDPR and the California Consumer Privacy Act give you rights over
your personal data — including the rights to access, correct, delete, port, and object to the
processing of it.

**Unless you turn on [the optional usage count](#the-optional-usage-count), the plugin and apps send
us no personal data.** That count holds a random ID, which you can use to ask us to delete it. The only
other personal data the project handles is the website's pseudonymous visit counts described under
["This website"](#this-website). Those hold no name, account, IP address or other detail we could
use to find your events, so in practice we can't single out your counts to show, correct or
delete them; you can object to them, and stop them in future, with a Do Not Track or Global
Privacy Control signal. Beyond that:

- **We do not sell or share your personal information**, and we never have.
- We do not use your data for advertising or profiling.
- The website counts and the optional usage count are processed by PostHog in the United States. If you are in the EU or UK,
  that is an international transfer, made under PostHog's data-processing terms. Nothing else is
  transferred, because we receive nothing else.

The data Scout works with lives in *your* files, *your* accounts, and *your* connected services.
You exercise your rights there directly — by editing or deleting your local files and git
history, and by using the privacy controls of Anthropic and of each tool you connect. If you
have a question about this policy, you can [contact us](#contact).

## Children's privacy

Scout is a productivity tool intended for adults in a work context. It is not directed to
children, and apart from the website's pseudonymous visit counts and the optional usage count we do not collect personal data
from anyone, including children under 16 (or under 13 where that is the applicable threshold).

## Changes to this policy

If Scout's architecture ever changes in a way that affects privacy — for example, if a future
hosted or sync service is introduced — we will update this policy and revise the "Last updated"
date above before that change takes effect. Because every change is tracked in git, you can see
the full history of this document in the repository.

## Contact

Scout has no hosted support desk. For privacy questions or requests, open an issue at
[github.com/Raven-Scout/Scout/issues](https://github.com/Raven-Scout/Scout/issues),
or, for sensitive or security-related matters, use
[GitHub Security Advisories](https://github.com/Raven-Scout/Scout/security/advisories) as
described in our [Security Policy](https://github.com/Raven-Scout/.github/blob/main/SECURITY.md).
