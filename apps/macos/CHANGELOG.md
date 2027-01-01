# Changelog — Scout for macOS

Scout's app and plugin share one version and one release (`vX.Y.Z`), cut with `scripts/release.sh`. Each
release's notes combine this file's section with [`plugin/CHANGELOG.md`](../../plugin/CHANGELOG.md).
Don't edit this file in a PR: add a fragment under [`changelog.d/`](changelog.d/README.md).
`scripts/release.sh prepare` writes them into each release's section.

## [0.19.1] - 2027-01-01

### Added
- **Health has plain words for a vault whose git history is damaged** (the engine's new `vault.git_damaged` finding).
- **Health has plain words for event triggers that have stopped working** (the engine's new `triggers.failing` finding).

### Changed
- Health's advice for a run script that doesn't mark its reads as unattended now also names
  `export SCOUT_DATA_DIR`, which `scoutctl kb` needs in a run.

### Fixed
- **A run on a local model with a name like `qwen3:8b` shows its model.** A name with a colon or an underscore was
  left out of the run's details.
- **A comment typed on several lines can be undone.** The engine now saves it as one line, but Scout still said "Undo
  isn't available for multi-line comments".
- **Setup checks "Limit per run" before it goes on.** An amount such as `5,00` or `$5` used to pass "About you", and
  setup then stopped at "Create your Scout folder" with the engine's own error. The field now says what to enter.

## [0.19.0] - 2026-12-31

### Added
- **Health has plain words for a budget check that doesn't work** (the engine's new `runs.budget_check_failed` finding).
- **Health has plain words for a schedule file with a mistake** (the engine's new `schedule.unreadable` finding).
- **Health has plain words for a schedule that can't start** (the engine's new `slot.start_failed` finding).
- **Health has plain words for a git merge left unfinished in the vault** (the engine's new `vault.merge_unfinished` finding).

### Changed
- Two messages that told you to run `/scout-setup` in Claude Code, which has retired, now name the terminal installer and `scoutctl setup`.
- **Setup's Connectors step can connect your tools.** "Connect your tools…" opens Claude's connector settings in your
  browser, and Scout looks again when you come back. A tool you haven't connected says "Not connected yet" instead of
  "Couldn't tell", GitHub and Telegram are listed only once they work on this Mac, and looking again keeps what you ticked.
- **Setup says what it needs and what it does up front**: a paid Claude plan, and that what Scout reads is sent to Claude
  through your own account. The spending limits are folded away under "Change limits", without the example daily budget
  that made Scout skip runs, and the Slack step says where to find your member ID and what happens without it.

### Fixed
- **A skipped run's card says why its AI tool wasn't used.** Every such card said Scout "couldn't confirm that tool
  keeps your notes private", whatever the reason. It now says when Scout couldn't reach the model on this Mac, when
  you haven't agreed to the tool, or when a setting names another model, and keeps the privacy line for when that is
  the reason. The menu bar and the run lists said "agent not allowed" for all of them; they now say the agent
  couldn't start, and the menu bar opens Health, where the reason is.
- **Snoozing an item again can be undone.** The new date replaces the old one, and Undo puts the old one back.
- **Setup no longer goes on without Apple's developer tools.** It used to finish without them, keep no history of your
  notes, and still say "Everything checks out". "Check this Mac" now waits for them and notices when they arrive.
- **Setup refuses a Scout folder inside Documents, Desktop or Downloads**, where macOS can stop the scheduled runs from
  reading it. A folder Scout already uses there still opens for a repair.
- **"Run your first briefing now" waits until you're signed in to Claude**, with a Sign in button beside it, instead of
  saying "Started" for a run that couldn't finish.

## [0.18.40] - 2026-12-23

### Fixed
- **Action Items: collapsing a card keeps the comment you were writing.** A click on an open card's title or
  header closes it, and an unsent comment in its composer, or an unsaved edit to a comment, went with it
  without a word, as it did when you left Action Items for another page. The text is now kept: open the card
  again, or come back to Action Items, and it is back where you left it, on an archived card too. A closed card
  holding one shows a small "Draft" tag. A kept draft goes when you Cancel it, when it is sent or saved, or when
  the action item is completed or archived with its comment box closed. With the box open the text stays, and
  is there again when you open the item, unless there is nothing left to open: the item left the file, or the
  comment you were editing is gone. Then it stays until the box closes. An item that gets its `[#TAG]` takes
  its drafts along, and the Board's details panel stays open on it. A card that shows another item after a
  change to the file never puts your text on that item. Mark Done on an item without a `[#TAG]` waits until its
  comment is sent or cancelled, in the List as on the Board, since a finished one has no comment box. A comment begun in the List is in the Board's details panel too, and what you type while a
  comment is being sent stays in the box. Reopening a card mid-Send doesn't offer Send a second time. A draft is never
  written to the vault, and quitting Scout asks first while one remains.
- **Action Items: collapsing a card no longer leaves a Tab stop without a ring.** When the comment editor had
  the keys, closing its card took the editor away, and the list only took the keys back once it noticed, a
  redraw later. The card now hands them to the list, on the card you closed, as it closes.
- **Scout can ask for permission to control your terminal** (`Scout.entitlements`, `scripts/sparkle-release.sh`).
  Released builds run under the hardened runtime and lacked the Apple Events entitlement, so macOS refused the
  commands Scout sends to Terminal without ever asking you. This covers the Install and Sign in buttons in setup, and
  opening an action item in Terminal, iTerm2 or Ghostty. The app is now signed with that entitlement, so macOS can ask,
  and the question's wording mentions setup. Sparkle's helpers don't get it. `sparkle-release.sh sign` reads the
  entitlements back from the signed app and its helpers, and stops the release if the app lost it or a helper has it.

## [0.18.39] - 2026-12-21

## [0.18.38] - 2026-12-19

### Documentation
- **The macOS app README's repo-layout block now matches the tree.** It listed a `docs/` folder that doesn't exist under `apps/macos/`, missed seven source folders (`Engine`, `Health`, `Help`, `Onboarding`, `Profile`, `Resources`, `Sessions`), and quoted stale test counts; the block now lists every top-level folder under `Scout/` plus `changelog.d/`, `design/` and `scripts/`, with no test counts.

## [0.18.37] - 2026-12-17

### Added
- **Action Items has a Board again.** A List / Board switch beside the date shows the day's items in columns: Urgent,
  To Do, Watching, Personal when there are any, and Done, which starts folded. The columns share the window's width, so
  nothing scrolls sideways. Click a card to open its details, where you can mark it done, snooze it or comment on it.
  The page opens with the List unless you had already chosen Board; change that under Settings > Action Items > Default
  view.

### Fixed
- **Editing or deleting a comment never lands on another comment.** When a run added or removed a
  comment above the one you were editing on the Action Items page, Save or Delete could change the
  comment that had moved into its place, on tagged and untagged items alike. An open editor now stays
  with its own comment. If that comment was removed or reworded in the file, the editor keeps your text
  and says it can't be saved, and a change the page hasn't picked up yet is refused instead of written.
- **The question before deleting a comment stays until you answer it.** It used to close by itself when
  a run removed that comment, which could crash the app. If the comment is gone, Delete does nothing.

## [0.18.36] - 2026-12-14

### Fixed
- **VoiceOver names the app's icon-only menus on macOS 27.** The action items page's ⋯ menu ("More"), the copy-format
  menus beside Copy in selection mode and on an action item ("Copy format"), an action item's "More ways to launch
  in Claude" menu and a Lab thread's ⋯ menu had an `accessibilityLabel` on a symbol, which macOS 27 announces by
  the symbol's own name ("go down"). Each is now named by an icon-only label and looks the same.
- **A failed step in first-launch setup reads its log to VoiceOver on macOS 27.** A selectable log added
  nothing to the step's combined label there, so the step read only its status and name. The label now spells out
  the status, the name and the log.
- **A run that was queued behind another run shows as a lock wait, not a failure** (`Scout/Health/RunLedger.swift`).
  The engine now queues a run that loses its wait for the session lock and records it as `queued` until it runs
  (#936). The Control Center reads that row like a lock skip: it isn't flagged for attention. Older app builds
  show a `queued` row as a failed run; update the app with the engine.
- **Run costs stay on the history list when the engine trims its usage log.** The engine now moves
  `usage-tracker.jsonl` to `usage-tracker.1.jsonl` when it reaches its size cap (#939), and the app reads
  that older copy before the live file, so the costs of earlier runs don't vanish right after a move.

## [0.18.35] - 2026-12-13

### Added
- **The Health panel words the engine's new `brain.drift` finding** (#929): when much of what scheduled runs follow was changed in place rather than assembled from Scout's tested instructions, the card says so plainly and offers to fix it with Claude.

### Changed
- **Health sorts what it finds by what it asks of you.** The Health page groups problems under "Scout
  isn't working", "Waiting for you", "Quick fixes", "Stopped by Scout's safety checks" and "For your
  information", from the engine's new groups, and an item's button opens the screen that fixes it.
  Settings ▸ Engine no longer lists the doctor's raw messages: it shows one line about Scout's health and
  an "Open Health" button. A card's title is always in plain words; the engine's own text is under
  Technical details.

## [0.18.34] - 2026-12-11

### Fixed
- **VoiceOver reads the text of a card's context note on macOS 27 again.** A selectable text adds nothing to a
  combined accessibility label there, so a callout in a card's context note read "Warning: " and stopped, and a
  task-list row read only "Not done". A quote or callout's label now spells out its kind, its title and its text,
  and a task row's label its text, as they show, without markdown.
- **The Knowledge Base note's ⋯ menu is named "Note actions" to VoiceOver on macOS 27**, where an
  `accessibilityLabel` on a menu left the button labelled with its symbol's own name, "More".
- The macOS 27 (Xcode 27) test job's focus checks wait for a list's focus state to follow its focus view instead
  of a fixed pause, which a slow runner outran.

## [0.18.33] - 2026-12-11

### Changed
- **The check that keeps the window's top out from under the title bar now covers every page**
  (`ScoutTests/Shell/MainWindowFitsWindowTests.swift`). It opens the real window with "Scout X is ready"
  above each page: Health, Changes and Knowledge Base joined Today, Sessions, Action Items, Schedules and
  Lab. It also checks that a full-height line in the sidebar can't push the window's top up, which is why
  only the page column needs the guard from 0.18.31.
- **The Changes page reads in plain sentences and asks you only what needs you** (`Scout/Changes/`).
  - One "Needs you" section at the top holds every question the page asks: a change waiting for your OK, a
    change whose trial says it made things worse, and the one-time question about counting sessions. It shows
    at most five rows (the rest one click away), and the sidebar badge is exactly its number of rows. When a
    change to Scout's own code is waiting on the Health page, the line under the title says so, with "Open
    Health", instead of "Nothing needs you".
  - "This week" lists what Scout changed about how it works for you, counts the rest on one line ("1 fix to its
    own scripts and checks · 2 updates of Scout") with the rows one click away, and lists the changes still on
    trial without repeating one already shown. When Scout changed one of its own rules without asking this
    week, it says so in one line with "See them"; older ones are one grey line at the foot of the history.
  - "You and Scout this week" replaces the engagement and noise numbers with two sentences that say what was
    counted: how often you responded and where (edits in this app, replies to its messages), how many days your
    Claude sessions drew on Scout, and what went unanswered. "Noise" is called "went unanswered" everywhere it
    is shown. The weekly chart is behind "Show trend".
  - "Did it help?" replaces "What it learned" with one paragraph built from the trials: how many finished and
    how they came out, how many changes share each trial (so no result belongs to one change), and whether the
    mistakes they were aimed at came back.
  - The long list of change cards is now the history as weeks, collapsed, each with its count by kind; a run of
    weeks with nothing in it is one line. The page says nothing about these numbers before it has read them.
- **Proposals from your own agents now show up where you look.** Scout reads your agents' inbox when it
  starts and whenever a new pull lands, not only while Settings is open. Today's "Needs you" says how many
  proposals are waiting, with a Review button that opens the review right over the main window, and the
  Settings row in the sidebar carries the count too. If the latest check didn't work, Scout keeps the last
  count it knew and says so, or says it can't tell; it never claims nothing is waiting when it doesn't know.
  Settings ▸ Engine ▸ Agent copies also keeps the count beside a refused pull instead of hiding it.
- **The sidebar is in a new order.** Today, Action Items, Sessions, Knowledge Base and Lab come first; Health,
  Schedules and Changes follow under "Scout itself", and Settings sits on its own at the foot. The "Scout"
  and "App" headings are gone. The Go menu's ⌘1 to ⌘8 follow the new order.
- **Less clutter in the frame.** The status bar no longer shows today's run cost or the name of the page
  you're on, the menu-bar panel drops its "Quick control" caption, and Settings ▸ Updates ▸ About no longer
  shows the bundle identifier. The menu-bar panel's urgent count is now a link to Action Items.
- **Health shows the last two weeks a day at a time, and takes over the run machinery from Today.**
  Each day is its own row with a small bar (a mark per run, filled for a run that finished) and one
  line on what happened; only the empty days before the first run on record fold into one. A day
  on which no run got through, including a day with no run at all, says so. Click a day to see its
  runs, each with its time only (the row names the day); "Show every run" opens the full, searchable
  run list with the activity calendar and each run's details, which used to sit on Today.
  Connectors and usage are one line each at the foot of the page. A run's "Show log" now checks for
  the file when clicked, the page is worked out once per change instead of on every redraw, and the
  "All runs / Needs attention" switch and the advice under past runs are gone (a fix belongs to a
  current problem, shown above).
- **The day rows read cleanly**: the bar never runs into the line beside it (a long day ends in
  "+N"), sits level with the date, and a long line wraps between its parts, never inside a bracket.
  "Fix with Claude" is outlined like the card's other buttons, and a usage limit's reset names the
  day only when it isn't the run's own.
- **Today gets a Runs card**, under "Needs you": the next run in large type with its time, how long
  until it and the Run now menu (while a usage limit holds, the first run after it, with the
  pause noted), the runs after it, and the latest five runs with how they ended. "See runs on
  Health" opens the full history. A notification about a run now opens it on Health.
- **One search box for the Knowledge Base.** Notes whose name matches come first, then notes that
  only mention your words, each with the first lines of the note so you can tell them apart. Scout's
  own records (logs, audits, queues) always come last, under their own heading. Every match is
  listed, not just the first thirty, and the map no longer has a search box of its own. When only
  Scout's records match, the page says so instead of looking empty.
- **An open note says how far to trust it.** A line under its name shows a lock when the note is
  private, when it was last verified, and who last changed it and why, each only when known.
  Comments you left for Scout in the note are listed under that line until Scout answers them.
- **"Linked from" sits at the foot of the note.** The Links and Graph panel beside the note is gone;
  the notes that link here are one click away under the note itself.
- **"Connections" opens the map on a note.** The button in a note's header opens the map centred on
  that note and its neighbours. The map itself now opens with Scout's records switched off, so it
  shows your own notes first; the legend turns them back on. The moving dots along the links are gone.
- **The reader is only a reader.** Editing happens in Obsidian, so the leftover Rich and Source
  modes, New note, Rename, Delete and the unsaved-draft store are removed from the app.
- **Answer a proposal right in the Lab's list.** Each suggested thread under "Needs you" is now a
  card with its whole question and two buttons, Approve and Decline, plus "Read first" to open it.
  The card stays until Scout has taken your answer; if Scout can't, the card says so in plain words,
  keeps the details one click away, and lets you try again. "Edit" is gone: to change a proposal,
  comment on it, and Scout reads your comment before it starts.
- **A thread's page reads top to bottom.** The question sits under the title. "What Scout believes
  now" comes first, with lists drawn as lists. "Latest results" and "Timeline" are one list, "What
  changed", newest first and each thing once; approvals move to a one-line history at the foot.
  Then "Still open", experiments when there are any, and sources five at a time under readable
  names. One box at the foot takes a comment on the thread, a question or an experiment, and an
  "Ask a new question" button asks a new one. Pause, resume, close and reopen wait in a ⋯ menu.
- **Marks are words.** "Experiment" and "Scout replied" replace the flask and speech-bubble marks,
  comments are signed with a name, and a thread Scout couldn't fully read says "May be incomplete".
- **Reopening a thread is instant.** A thread you have read shows at once and refreshes behind the
  scenes; if that refresh fails, the page keeps the copy you were reading and says so. Opening a
  thread no longer re-reads the whole Lab unless one of its experiments is running.
- **Problems are said plainly.** When the Lab or a thread can't be read, or Scout isn't ready yet,
  the message says what happened in everyday words, and Scout's own words wait behind "Technical
  details".

### Fixed
- **Changes counts everything waiting for you.** With more than five things in "Needs you", the
  line under the page title, the sidebar badge and Today's row now give the full number, not five,
  so they agree with the section's "Show N more".
- **The Settings row's tooltip names everything its badge counts.** With proposals from your agents
  and an update both waiting, it says so, says which part of Settings holds each, and still shows ⌘,.
- **Agent copies checks once at a time.** Two folder changes arriving together start one background
  status check, not two.
- **VoiceOver:** Health's expandable rows say whether they are open, and the Lab's Cancel and Send
  say what they apply to.

### Performance
- **A poller never stacks a second engine read behind a slow one** (#938). The Changes tab, engine health, run
  ledger and schedule readers skip a timer tick while their previous `scoutctl` call is still running; a file
  change or an action of yours still reads at once. A read still running after three of its poller's intervals
  counts as hung, so the next tick reads again instead of waiting for it forever, up to two reads at once; a hung
  read that answers late never replaces a newer schedule.

## [0.18.32] - 2026-12-10

### Changed
- **One-off runs read the engine's reason for a refusal** (`Scout/Schedules/OneOffRuns.swift`): the app asks `scoutctl schedule run-once --json` and words a refusal by its fixed reason code, so rewording the engine's message no longer loses the reason. An engine older than `--json` is asked again without it, and the app reads its words as before.

## [0.18.31] - 2026-12-10

### Added
- **One-off runs on the Schedules page** (`Scout/Schedules/OneOffRuns.swift`): "Start a one-off run" has a button each for a briefing, a consolidation, a dreaming run and a research run. Such a run belongs to no schedule, so every schedule's next start and wait stay as they were. It uses the engine's `scoutctl schedule run-once`. A refusal says why in plain words: a run is going or starting, a Claude usage limit holds runs until a given time, or the scheduler was starting a run that moment. A one-off briefing or consolidation needs the vault brought up to date first (`/scout-update`).
- **One-off runs are named for what they were** (`Scout/Utilities/PlainLanguage/DisplayName.swift`): Today, Health and the run list call them "Briefing (one-off)", "Dreaming (one-off)" and so on. They are filed under their own kind, carry no "Run again" and get no extra "Started by you" mark.
- **A new schedule can't take a one-off run's name** (`Scout/Schedules/SlotDraft.swift`): `briefing-oneoff` and the other three are refused while you type, as the engine would refuse them on load.

### Changed
- **A run a Skip schedule skipped because the Mac was asleep is shown, in plain words.** The schedule's row on the
  Schedules page says "Skipped its last run: the Mac was asleep or off then", as information, not a warning. Health's
  "Everything else" list names the schedule instead of repeating the engine's sentence. When a Skip schedule hasn't
  run for days because the Mac keeps sleeping through its time, its Health card says it's set to Skip and suggests
  keeping the Mac awake then or setting it to Run late.
- **Skip's description says what Skip now does.** A schedule set to Skip runs only on time: when the Mac was asleep
  or off at its time, that run is skipped and the schedule waits for its next time; a run that is late only because
  Scout was busy still runs. The old sentence saying Skip works the same as Run late is gone (it was true until the
  engine change in this release).
- **The new Sessions list works from the keyboard** (`Scout/Sessions/Views/SessionsSectionsView.swift`): it is one Tab stop, ↑ ↓ Home End move between sessions and open each one's pane, and VoiceOver names the session the keys reach. A session listed twice (it needs you and its helpers are working) is one stop.
- **A schedule's row carries its needs-a-look action** (`Scout/Schedules/SlotWarningLink.swift`): VoiceOver's "See what happened" opens Health from the row the arrow keys are on.
- **Sessions shows only the sessions that are live** (`Scout/Sessions/`): "Needs you", "Working now" and "Waiting on GitHub", each session one row with a plain sentence saying why it is there. A session that needs you has "Open in Claude", which brings Claude's desktop app to the front; "Resume in a terminal" is under "Details" in the session's pane. Paused, idle and finished sessions are no longer listed.
- **Action Items is one view** (`Scout/ActionItems/`). Scout's focus picks are drawn as item rows, at most five; the other urgent items fold under "Also urgent"; every other section is one line with its count. A row is one line with its next step or "Waiting" / "Blocked" under it, and opens to the full card in place. Inbox, Loose ends and Set aside offer "Review the oldest 10", one item at a time. Snoozed items are gathered under one "Snoozed" line.
- **Schedules is one list of what is still to come** (`Scout/Schedules/`), grouped by day with the next run marked. A schedule opens for editing from its row, and the less-used settings are under "More". While runs are paused the list says when they start again and promises no times. A new schedule takes an ordinary name.

### Fixed
- **The window's top no longer slides under the title bar** (`Shell/PageFitsWindowHeight.swift`). While
  "Scout X is ready" showed above the page, or on a page with a line of text held to its full height
  outside its scroll view, the main window's split view grew taller than the window, which then showed
  its middle: the page title sat under the window's "Scout", the sidebar's first rows under its close,
  minimise and zoom buttons, and the status bar was gone. The detail column, banner included, now asks
  for no minimum height, so every page lays out inside the window.

### Removed
- **The Action Items View menu's code** (`Scout/Profile/ActionItemsDisplayMenu.swift`): nothing showed it once Action Items became one view.
- **The Sessions table, search, project filter and state chips are gone**, with the Board/Table switch and the "other sessions" line (`Scout/Sessions/`).
- **The Action Items Board and Topics views are gone**, with the List/Board/Topics switch, the status tabs, the section chips and the View menu (`Scout/ActionItems/`). Settings > Action Items no longer has "Default view", "Group" or "Done range".
- **The Schedules table, cards and timeline views and the filter chips are gone** (`Scout/Schedules/`). "Run now" is no longer on a schedule's edit form; Today and the menu bar still have it.

## [0.18.30] - 2026-12-09

### Added
- **Sign in to Claude again.** When the Claude login scheduled runs use ends, or is about to, the health banner, the Health page and a failed run offer "Sign in to Claude again": the app opens your browser, waits for the approval and says when the login now ends. No Terminal, `claude` or `/login`.
- **A notification five days before the Claude login ends**, at most once a day, with a "Sign in again" button that opens the sign-in. It follows the "notify on failure" setting, is taken back once it no longer applies (renewed, signed out, runs moved to the fallback, or notifications turned off), and never names the account.
- **Settings shows your Claude login first**: when it ends, or that you're signed out, with "Sign in to Claude again".
- **Runs that lose their claude.ai connectors to the fallback sign-in** say so in plain words and offer "Use my Claude login instead", which asks first and then removes the fallback.

### Changed
- **The long-lived sign-in is now the fallback.** Its button reads "Set up the fallback sign-in", and Settings and the setup flow's last step file it under "Fallback sign-in (no connectors)", since scheduled runs that use it get no claude.ai connectors.
- **Runs that failed because a login couldn't be refreshed no longer offer a sign-in.** Signing in again doesn't fix that failure, and the fallback would cost every run its connectors; the run's row says a fix is coming in an update.
- **The first page is now "Today"** (`Scout/ControlCenter/`). It replaces the Control Center's banners, tiles and cards with one screen: a one-sentence status line, "Needs you" (at most five rows, each with one button to the page where the decision is made), what Scout's runs saved since you last looked, today's five focus items, and the next run with a single "Run now" menu. The schedule card, heatmap, runs list, usage and connector cards follow under "Runs, usage and connectors", open until you close them.
- **Health says what needs you in plain words** (`Scout/Health/`). The page opens with a one-sentence verdict and sorts its cards into "Needs you", "No action needed" and "Upkeep". Each card is a plain title, at most one line on what to do, and one button; the engine's own sentence, commands, paths and ids are behind "Technical details". Cards about one event are merged, for example a usage-limit pause and the runs that limit stopped.
- **Sessions leads with the sessions that are live** (`Scout/Sessions/`). Sessions that need you, are working or are waiting show as cards; the rest fold into one line with a count and "Show". Branch and model lines are off the cards.
- **Action Items opens shorter** (`Scout/ActionItems/`). Urgent cards start closed, and every section except Focus and Urgent folds to a header line with its count. Empty sections aren't drawn.
- **Schedules are listed by time of day**, and the page no longer shows a spinner or "0 active" before the schedule has been read (`Scout/Schedules/`).
- **Changes explains each change in words** (`Scout/Changes/`). The detail sheet is as tall as its content and says what kind of change it is, whether it is on trial, and which files it touched; the exact edit is behind "Technical details", with added and removed lines tinted. Rules Scout changed without asking more than two weeks ago are one line with "Show", not a card. A change with nothing more to say than its row no longer opens a sheet.
- **The Lab opens on findings, not on its manual** (`Scout/Lab/`). With no thread chosen, the right pane shows the newest finding under the question it answers, what it changed, and up to three more. The manual is behind "How the Lab works". A proposal's row says when it was proposed and how many questions it starts with.
- **The Knowledge Base opens on "New and changed"** (`Scout/KnowledgeBase/`): the notes saved since you last looked, grouped by the run or session that saved them. The map and note health are one click away and the map is only drawn when asked for. The tree shows the knowledge folders first and groups the rest under "Scout's records". Returning to the page no longer rescans the vault.
- **A note is read in the app and edited in Obsidian.** The note header has "Open in Obsidian" in place of the Read/Rich/Source switch, Save and Reload. In-place fixes and ticked tasks save themselves.

### Fixed
- **The newest week's bar in the Changes engagement chart no longer runs past the chart's edge** (`Scout/Changes/TrendModel.swift`). The time axis now ends at the end of the current week in all four ranges.
- **"This verdict is wrong" no longer shows on a change that has no verdict** (`Scout/Changes/Views/ChangeDetailView.swift`).
- **"Testing now" on the Changes page shows the real count** when only the soonest-ending trials are listed.

### Removed
- **New note, Rename and Delete are gone from the Knowledge Base**, with the Rich and Source editors' controls (`Scout/KnowledgeBase/`). Notes are created, renamed and deleted in Obsidian. The editor code is still in the app and is no longer reachable.
- **The Control Center's "Repo state" and "Keyboard" cards, its Now/Today/Next tiles and its Signals card are no longer shown** (`Scout/ControlCenter/ControlCenterView.swift`).
- **The Knowledge Base overview's Index, Channels, Lab and Ontology chips are removed**, with the Map/Health switch (`Scout/KnowledgeBase/Views/KBOverviewView.swift`).

## [0.18.29] - 2026-12-08

### Added
- Each Lab thread now opens with where it stands and its latest results, and the Lab list shows each thread's newest result.
- The Lab tab explains itself on a first visit, in five short steps you can bring back with "How the Lab works".
- The "Sign in with Claude" sheet now warns that scheduled runs using the long-lived sign-in get none of your claude.ai connectors (Granola, Slack, Gmail…). After a sign-in or a check, the result line says so too when the check found none.

### Fixed
- **Clicking Scout in the Dock opens the main window again when "Start in menu bar" is on.** That setting launches Scout without its window, and macOS never created the window on a Dock click afterwards, so the Dock did nothing (`AppDelegate.applicationShouldHandleReopen`). This mattered most where the menu-bar icon is hidden behind the notch, which left the Dock as the only way in. Scout now opens the window whenever you click its Dock icon and the window isn't on screen. It still starts in the menu bar, and a window you minimized comes back the same way.

## [0.18.28] - 2026-12-08

### Added
- **Sign in with Claude** for scheduled runs, in Settings ▸ Engine and the last setup step: one button opens your browser and, once you approve, gives scheduled runs a sign-in of their own that lasts a year. Scout checks it before saying it worked, reminds you about 30 days before it expires, and "Use my Claude login instead" switches back. No Terminal and nothing to copy (#894).

### Changed
- A run that couldn't sign in to Claude, the health banner and the Health page now say "Scheduled runs can't sign in to Claude" and offer **Sign in with Claude** right there, in place of a Terminal command (#894).

### Performance
- A usage refresh, a run ledger re-read or an engine check no longer redraws the whole app. Each part of the window now follows only what it shows: the usage card and the status bar's cost follow the usage summary, the run-health banner follows the run ledger, and the sidebar's badges and dots, the setup screen and Settings change only when a badge, a dot or the engine's setup state actually changes. Before, any of these refreshes redrew the Control Center, the sidebar, the menu-bar panel and the Settings window together.

## [0.18.27] - 2026-12-03

### Added
- **A Changes tab (⌘6) shows what Scout changed about itself, and lets you undo it.** Each change Scout makes to its own instructions or scripts gets a card: what it changed, why in plain words, how its test is going, and the diff. Undo asks first, then queues the undo for Scout's next run, or says why Scout can't undo it. Mark wrong flags a change that hurt. A strip at the top holds the changes to what Scout may do on its own; they wait there until you approve or reject them after reading the diff. A chart shows how much you've used Scout over time, with each change marked on it.
  - On first visit the tab asks once whether Scout may count your Claude sessions outside the vault that used Scout (only that one did, never what it read). You can change the answer in Settings.
  - An edit you make in the app (action items, boards, knowledge-base files) now counts as a sign you rely on Scout.
- **The Lab tab (⌘7).** Follow Scout's research threads: each thread's question, what is understood, its open questions, experiments and timeline. Approve or reject proposed threads, pause, resume, close or reopen them, comment on a thread or a single question, and veto or stop an experiment. A comment, a veto or a stop can't be undone: research runs act only on comments Scout knows you posted, so to take a comment back, post a follow-up.
  - What you do in the Lab counts as a sign you rely on Scout, like an edit to an action item.
  - Like the Changes tab, the Lab looks for Scout's engine again when an update has just replaced it, so a read or an action in that window still works; if the engine still can't be started, it says so and to try again in a moment.

### Changed
- **Lab pages are read-only in the Knowledge Base, so change them from the Lab tab.** The Knowledge Base still reads, maps, searches and links to them; a rename elsewhere leaves the links inside them as they are and says so.
- The Knowledge Base overview links the Lab instead of the research queue.

### Fixed
- **A decision made while Scout's engine is being updated no longer fails.** The Changes tab, Settings ▸ Agent copies (and its Review) and Run protection run the engine Scout last found. An engine update replaces that engine, and until the next health check an Approve, Undo or Accept pressed in that window failed with "Couldn't run Scout's engine". Now, when the engine can't be started, Scout looks for it again and runs the action once on the engine that is there, waiting a few seconds if the update is half way. Nothing is applied twice: Scout only tries again when the first attempt never started. If the engine still can't be started, the message says so and to try again in a moment.

### Removed
- **The Proposals and Wishlist tabs are gone.** The Changes tab replaces them: Scout no longer writes proposals for you to approve, and wishlist items show up as the reason behind the changes they led to. The `dreaming-proposals.md` file and the wishlist folder stay in your vault untouched.
- **The Research tab** and its research-queue folder setting, the last one in Settings ▸ Advanced ▸ Folders, so that section is gone too. The Lab tab (⌘7) replaces the Research tab. The research-queue folder stays in your vault untouched.

### Security
- **Approve checks the diff you see against the hash it sends.** The review sheet now works out the approval hash of the diff on screen and sends your approval only when it matches the one the engine gave; otherwise it re-reads the change and asks you to review it again.
- **The Changes tab shows changes Scout made to its own rules without your OK.** A new strip lists them in plain words, each flagged change carries a "Without your OK" pill, and the digest card counts the ones that still stand. Open one to undo it. When Scout couldn't check, the strip says so.

### Performance
- **The Changes tab refreshes with one engine call instead of three.** It reads `scoutctl changes snapshot --json`, so the digest no longer recomputes the change history and engagement. An engine without that command still gets the three separate reads.

## [0.18.26] - 2026-11-30

## [0.18.25] - 2026-11-30

## [0.18.24] - 2026-11-25

### Fixed
- **A protected file Scout couldn't put back now says why.** A run's detail and the Run protection card used to say only that "a tag or the stash" still held the change. Scout now also leaves a branch alone when another session has it checked out, and both places say so, adding that a reset or stash in that worktree won't remove a committed change.
- **A click on a list gives it the keys.** A click on a Schedules row or card, a Knowledge Base tree row, or
  any part of an Action Items card now makes it current and lets ↑ ↓ move from there, even when the keys were
  elsewhere, such as the sidebar or the search field. Before, on a page just opened from the sidebar, a click
  picked the item but ↓ did nothing until Tab had once reached the list. A click into a comment editor, or
  one that selects text, keeps the keys there.
- **Tab reaches the Action Items list.** Tab from the search field now stops on the list itself, where ↑ ↓
  move through the cards. Before, Tab passed it by and landed on the first card's buttons.
- **The Schedules table keeps the keys when it stacks into cards.** At narrow widths, a click on a row opens the
  details pane and the table becomes cards. The focus now stays on the list, at the clicked schedule, instead
  of jumping to the "Table" button.
- **Switching between Schedules' Table and Cards keeps the keys on the list.** Before, the switch sent them to
  the sidebar, or with Keyboard navigation on, to the status bar.
- **One Tab stop per list.** With Keyboard navigation on, every Schedules row and card and every Knowledge Base
  tree row was a Tab stop of its own, and the Table's first row came before the list. Now Tab stops once on
  the list, before its rows, and the arrow keys (and Return in the tree) reach every item.
- **The Schedules table's focus ring is whole.** The ring on the current row was clipped to a faint line, and
  at the window's edge it disappeared. It is now drawn inside the row, like the ring on a card.
- **Action Items: the "Context note" control rings as one piece.** Its focus ring circled the small arrow
  alone, across the card's edge and through the word. Arrow and label are now one button, which a click on the
  label opens too.
- **Action Items: a ref link is one Tab stop.** A card's link to a note sat under the description as a second
  Tab stop for the same link as the chip in the card's header. While the header shows its ref chips, that
  chip is the link's one stop.
- **VoiceOver names the item the arrow keys reach.** In the Schedules list, the Action Items list and the
  Knowledge Base tree, ↑ ↓ now read out the new current item, which a list's single Tab stop otherwise left
  silent.

### Performance
- The Control Center opens and redraws quickly again on a vault with thousands of run logs. Its Today tile, Signals card and usage card no longer parse dates through ICU once per run on every redraw. The Settings window no longer asks macOS whether Scout launches at login every time any part of the app changes. The usage summary is read once at a time and redraws the window only when it changes.

## [0.18.23] - 2026-11-23

### Fixed
- Edit and delete no longer show on task comments `scoutctl` can't address: inline `//==<< … >>==//` notes, quote-line comments, a comment after a blank line, and comments under a child task. They used to fail, edit a different comment of the same task when one of these sat above it, or, in a list indented by one space, reach the next task's line. Each comment now carries the index the engine gives it. (#556)

## [0.18.22] - 2026-11-22

### Fixed
- Telegram replies (the run that answers your Telegram messages) now show in the Runs list, the Health page and the Type filter as "Telegram reply", with their commits linked. Before, the app left them out. The Glossary explains the term. A run kind from a newer Scout engine is left out of the list instead of being shown as a different kind.
- A run queued behind another run now shows as "Waiting for another run" instead of "Didn't finish". A run waits up to 30 minutes for the run before it to end, and the app used to count that wait against the run's own time limit. A consolidation queued behind a long dreaming run was marked "Didn't finish" after 20 minutes of waiting. The app now gives the wait in full first, then the run's usual time limit, for every kind of run. This includes Telegram replies, whose limit is now 45 minutes after the wait.
- A new version of Scout no longer goes unnoticed for up to a day. Scout now checks for updates every hour instead of once a day (`Scout-Info.plist`); while an update it found waits for you, it doesn't check again until you install, skip or close that one. When a scheduled check finds a new version, Scout shows a "Scout X is ready" banner at the top of every page, with **Update now**, and sends one macOS notification for that version (as soon as Scout's notifications are allowed, if they're off). Sparkle's own update window no longer opens by itself, where it could land behind other apps; the banner and the notification bring it up, and a click while the update is still downloading opens it once it's ready (`Scout/Shell/AppUpdateBanner.swift`, gentle reminders in `Scout/Services/Updates/AppUpdater.swift`).
- **Settings and the Doctor window no longer call a problem healthy (UI audit T4).** Settings ▸ Engine showed
  "1 problem · 3 warnings" labelled "Healthy, with warnings", because it checked the install's verdict
  before the runs'. Its Health row now takes the worse of the two, in the Health page's words and colours:
  "Needs attention" in red, "Needs a look" in amber, "Healthy" in green. A failing Runs row is red, not amber.
  The Doctor window had the same slip and now reads "Scheduled runs need attention" in red. A broken engine or a
  health check that couldn't run is red in Settings as in the status bar. The Health page no longer says
  "Scheduled runs are healthy · 1 problem" when the problem is the engine's: it reads "Scout's engine needs
  attention".
- **The menu-bar panel's problem button opens Health.** It said "Open Settings" where Control Center says
  "Open Health". Failing, paused or held-back runs, a failed last run and engine warnings now open the
  Health page, from the panel and from the status bar. Settings stays the place for setting up, repairing a
  broken or unreadable engine, and allowing an agent to run.
- **The Schedules table fits at every Text size.** Its columns widen with the text, so "weekdays" no longer
  wraps to "weekda / ys" and the COOLDOWN header stays on one line. When the words don't fit, the days column
  shows the day dots alone, with the words as their tooltip. When the columns don't fit either, each schedule
  shows as a card, keeping the table's 24-hour times. The table never scrolls sideways.
- **Schedule cards never break a word.** At Largest text a narrow card broke "Consolidation" mid-word and grew
  taller than its neighbours. The type pill keeps one line, moving under the time when the two don't fit side
  by side, and cards in a row line up at the top.
- **The status bar grows with the Text size.** At Largest text its row was taller than the bar, spilled over
  the bottom of the page and covered the end of the last Schedules card. The bar is now as tall as its row.
- **Sessions lanes show whole cards.** A lane wraps its cards onto more rows instead of scrolling sideways,
  which cut the last card off at 1280 and 1600 pt. Its Stale and Done buttons sit beside the lane's title, and
  the cards they open start under a labelled rule. The Stale and Done state filters show those cards open:
  with "Show recently done" on, the Done filter left every lane empty, its cards folded away.
  The detail pane appears only once a session is picked, and can always be closed, so the empty "Pick a
  session" pane no longer takes a quarter of the window.
- **Action Items has one "Done".** "Done" was both a status filter and a section chip. The section chip is
  gone; the status filter's Done shows the same completed list.
- **One focus ring at a time in lists.** While the Action Items list, the Schedules table or cards, or the KB
  file tree had keyboard focus (on Tab, after a click, or after Done), every button inside it drew a ring, and
  with Keyboard navigation on, the button Tab moved to inside it drew none. Now the list's own Tab stop rings
  only its current card or row (the first one when none is current), and a button Tab lands on inside it
  shows the system focus ring while the list's ring goes away. While such a button has the focus, the arrow
  keys, Return, Space and Esc leave the list's cursor alone.

## [0.18.21] - 2026-11-21

### Added
- **Review what your agents proposed, in Settings ▸ Agent copies (#550 V4b3).**
  - **Each agent with an inbox gets its inbox in a line:** how many proposals wait for your review, or why the
    last pull was refused. When the engine offers it, a **Review** button opens a sheet with each proposal.
  - **How the text is shown:** each item is headed `FROM AGENT delegate-<id>`. The agent's text is plain
    monospaced text (never Markdown, no links), with hidden characters shown as `\u{…}` and look-alike words
    flagged.
  - **Accepting** opens a confirmation that repeats the agent's id and the full text, with an "Accept from
    delegate-<id>" button. Reject is one click.
  - **Accepted observations** can be promoted or made private again. Each first shows a preview: the exact text
    and exactly which agents will see it, or stop seeing it. The button names those agents ("Promote to
    delegate-a, delegate-b", "Make private again: hide from …"). The app passes the preview's hash back and
    promotes to exactly the agents it named. A refusal shows in the engine's own words.
  - **What the app may run:** every `scoutctl inbox` command goes through `InboxReviewService`, which allows only
    review, accept, reject, promote and unpromote. A source-scan test fails on any other use. Pull, apply,
    revert and sync stay with the schedule and Terminal.
- **"Resolve with Claude" on health, connector and run banners.** The Control Center's run-health and
  connector banners, the Health page's findings and a run's problem (failures, orphaned and
  rate-limited runs, and the safety skips, not routine skips) get a button that opens a new Claude Code
  session in Claude Desktop, in the vault, prefilled with an investigation prompt the engine builds
  (`scoutctl health resolve-prompt`). The chevron offers the terminal, chat and Cowork, as on action
  items. Nothing is sent until you send it. The button shows only on an engine that advertises
  `resolve_prompt_v1`, and the app refuses a prompt the engine built for a different vault folder.

### Fixed
- **The note header keeps the note's name readable at larger text sizes.** At Largest the folder
  path shrank to a bare "…" and the name to a few letters before the controls moved to their own
  row; the header now makes room in step with Settings ▸ General ▸ Text size.
- **A refused undo no longer guesses who changed the file.** When a file changed after your edit,
  Edit ▸ Undo said it was probably a scheduled run; it now just says the file has changed since
  your edit, which is true whether you, another app or a run changed it.
- **The knowledge map's saved layout is now readable only by your account.** It lists where your
  notes are, private ones included. A layout saved by an earlier version is locked down the next
  time the map opens.
- **The window no longer jumps when a banner appears at the top of a note.** An "Unsaved draft" or
  "changed on disk" banner moved the window's content up under the title bar, out of reach.
- **The note header gives the path more room:** a narrow folder path ends in "…" instead of a clipped
  letter, and the controls move to their own row before the note's name gets cut short.
- **The Knowledge Base reader and map hold up at 1280 pt and on a big vault (UI audit T1).**
  - **The note header no longer collapses in a narrow reader.** The path truncates in the middle (folders
    first, then the note's name), Reload is an icon, Save and the Read | Rich | Source switch keep their size,
    and when there isn't room for both the controls move to their own row above the path. Before, with the
    sidebar, file tree and Links panel open at 1280 pt, the path wrapped a letter per line and Save stacked
    vertically, which could push the page up under the title bar.
  - **The Links panel can be hidden,** with a button in the note's header, and it starts hidden on a page
    narrower than about 1180 pt (a window under about 1400 pt). Your choice is kept.
  - **A note with an unsaved draft says so.** Opening it shows an "Unsaved draft" banner, in every mode, with
    Save and Discard Edits…; notes with drafts get a dot in the file tree, and so does a closed folder holding
    one. The home button and the path's root ask before leaving a note with a draft: keep the draft and leave
    (the default), discard the edits, or stay.
  - **A change on disk under unsaved edits shows at once,** in a banner naming the note, with Save My Version
    and Reload… (which asks before discarding). The check also runs when you switch back to Scout.
  - **The map no longer comes back blank.** It drew only on animation frames, which WebKit holds while it
    treats the page as hidden, so a map could have all its notes and never draw them. It now draws as soon as
    its notes arrive and again whenever the page is shown; a map page that hasn't started within a few seconds
    of being shown is reloaded and given back what it showed. A new test hosts the real page in a window and
    checks it is drawn on a first visit, after opening a note with a draft, and after leaving and coming back.
  - **The map's Notes and Explore panels collapse,** each with its own chevron, and start collapsed on a
    narrow map; selecting a note opens the side panel again. The map frames the notes in the space the panels
    leave free, measured from the panels as drawn, instead of squeezing a 1,400-note vault into a 100 pt
    cluster behind them.
  - **The map reopens on its last layout after a relaunch** (kept in `~/Library/Caches/Scout/kb-map/`, one
    file per vault), so a big vault no longer lays itself out from scratch on the first visit of every launch.
    Positions that aren't finite numbers are dropped, so they can't make the map's load unencodable.
- **Knowledge Base search no longer misses a note it hasn't seen yet.** The sidebar's "Search notes…"
  results were worked out once, just after you typed, and then kept. A search typed while the knowledge base
  was still being read, or before a new note was picked up, kept saying "No results" for that note even after
  it appeared in the file tree. The results now update whenever the tree is read again, so the note shows up
  as soon as the tree has it.
- **One schedule has one name across Control Center.** The Upcoming strip, the menu-bar Upcoming rows and the
  status bar's next run now name a default schedule from its slot key ("Midday consolidation", "Nightly
  dreaming"), as the Runs list does for its finished runs. They used to name it by its type ("Consolidation",
  "Dreaming"), which didn't tell the four consolidation schedules apart. A schedule you named like a
  hand-started run (`weekly-manual`) reads "Weekly manual" in both places.
- **The Runs list's Type filter files a run by its schedule.** A run's type there comes from its run ledger
  row's key (slot, or mode when the slot is unknown), not from its log's file name and hour. A schedule you
  made in the app, such as a 1 AM `overnight-research` slot of type research that runs `run-scout.sh`, is
  filed under Research instead of Morning briefing, using the slot's type from the schedule. When a run's
  slot is unknown and its mode names it, search matches the mode too.
- **The "Started by you" badge shows on a run you started with Run now.** A run's log never says who
  started it, so the badge never appeared. The run ledger now records Run now as `trigger: manual` (see the
  plugin's entry), and the run shows the badge, named after its schedule ("Evening consolidation"). A
  hand-started run whose name already says "(manual)" doesn't get it as well: the badge and the name read
  the same key.
- **Control Center names each run the way the Health page does (UI audit T2).** A run's name now comes from
  its run ledger row's schedule (`slot`, or `mode` when the slot is unknown), not from its log's file name. A
  1 AM run the ledger records as `overnight-research` used to read "Morning briefing", because its log is a
  plain `scout-…` file and the hour alone made it a briefing. The log-name guess is still used when a run has
  no ledger row, for example while it is still going. The run list, the run detail, the menu-bar panel,
  status lines, notifications and Health's skip messages all use the new name, and searching the run list
  matches the run's schedule, not the old guess. Health and Control Center now name hand-started runs the
  same way ("Dreaming (manual)", not "Dreaming manual"; a hand-run `/scout-consolidation` at 2 PM reads
  "Consolidation (manual)"), and the "manual" badge is left off a run whose name already says so.
- **The run list is headed "Runs".** It was headed "Sessions", the name of the Agent Sessions page. Its
  search field, empty state, the page subtitle and the heatmap count ("238 runs · 1 mo") now say runs too.
- **The run list drops its commits and cost columns.** Both only ever showed dashes: commits load only when
  a run's detail opens, and runs rarely carry a cost. The run detail still shows both.
- **Selecting a run no longer renames the main window.** The window stays "Scout"; the detail header names
  the run.
- **No more raw markup in five places** (UI audit T3). A Research or Wishlist title written in YAML quotes no longer shows its escapes (`\"`), and Proposals titles read their quotes the same way. A `**` that pairs with nothing is now found wherever it is, not only when it is the last one, so Research cards stop showing a literal `**`. The run detail's fallback log tail and the Knowledge Base's "Linked from" and search-result snippets show plain text, with no `**`, backticks or table pipes. Card titles, Proposals titles and their undo labels lose their inline markup but keep a leading `>` or `#` as written. Health, problem banners and Settings help show the engine's commands in monospace instead of in backticks. The new `PlainText` helper does both, and it never makes a link. A guard test (`RawMarkupGuardTests`) keeps those places routed through it and fails on any "(s)" plural in the app's own strings.
- **A very long line can't stall the app.** Code spans are now found by a linear scan (`CodeSpanScanner`) instead of a regex that took seconds on a 10 KB line of backticks. Unclosed `[[` and `[` no longer rescan the rest of the line. The run detail reads its log off the main thread and cuts lines longer than 2,000 UTF-16 units, at a character boundary.
- **The diagnostics export counts in real plurals** ("1 error, 2 warnings"), not "error(s)".
- **Unclosed math can't stall a card.** Cards clean up `\(…\)`, `\[…\]` and `$$…$$` math with a linear scan. The old regexes rescanned the line from every opener that never closed, so 25,000 unclosed `\(` took 9 s, and longer on accented text. Every replacement, and every stray `**` a card drops, is now made in one pass instead of copying the whole text once per change. The output is unchanged.
- **A task's trailing links can't stall it either.** The row of link chips at the end of a task is found by walking back from the last link. 8,000 links followed by a word used to take 21 s.
- **One rule for what is a wikilink.** Inline text, the Knowledge Base's links and backlinks, rename, a task's trailing link chips and its `Refs:` line now all use the same `[[target|alias]]` rule. Neither part may hold a newline, the target may not hold `[` or `]`, and the alias may hold only a balanced `[…]` (`[[alex|Alex [ext]]]`). Before, only inline text refused those, so a note could list a backlink that never showed as a link. The table form `[[target\|alias]]` now names the right target in task chips and `Refs:` too.
- **A rename no longer rewrites what isn't a link.** Links whose target or alias holds a newline or an unmatched `[` keep the old name when the note is renamed, because the app no longer counts them as links. The engine's `kb lint` still counts them, so after a rename it reports them as dangling. An inner link inside an unclosed `[[`, as in `[[a[[alex]]`, is now found and renamed.

## [0.18.20] - 2026-11-20

### Fixed
- **A run whose claude has hung shows "Didn't finish", even while the lease keepalive keeps writing its log** (review of #701; `Scout/Services/RunProgress.swift`, `SessionLogService`). Since #701 a running run stayed Running as long as its log was written recently, and on a vault linked to Agnes the lease keepalive writes it every five minutes whether or not claude does anything. The app now reads the line the engine's progress watcher keeps in `.scout-logs/.scout-session.lock.alive`: how long, in awake time, the run has gone without burning CPU or starting or ending a tool. While that line is fresh and names the run's log, the run is "Didn't finish" once that stall passes its type's cutoff, and a slow run that keeps working stays Running however long its log is quiet. A run that stalled and then resumed is Running again at the next sweep, since claude writes nothing to its log for a file event to catch. The line is read without following a link or blocking on a FIFO, at most 4 KB, and trusted for at most 630 s and never with a future time, so a run can't forge itself alive. The engine's lock reaper and `scoutctl health` read the same line against the same rule. The "Didn't finish" problem now says that the engine stops a stuck run after 2 hours without progress, since the app gives up sooner (20 minutes to 2 hours by run type). Without a line (a vault whose runners predate it, until `/scout-update`) the app keeps #701's rule.

## [0.18.19] - 2026-11-19

### Added
- **The brand fonts ship inside the app** (`Scout/Resources/Fonts/`, `Scout/Utilities/DesignSystem.swift`; UI audit #106). Newsreader (16 pt optical cut, with its italics) for the reading voice and JetBrains Mono for data, each in the three weights the app draws, with their SIL Open Font License texts beside them. Serif text gets extra leading to match the system serif it replaces, and the Knowledge Base editor and web pages use the same faces. They are registered for the app's own process at first use, and nothing is fetched at run time. Before, they only showed on a Mac that had them installed, so most people saw New York and SF Mono.
- **A quiet button role, `.dsQuiet`** (`Scout/Utilities/DSButtonStyle.swift`): grey text, no chrome, one step darker on hover. Dismiss, Cancel, Copy details and Reload use it (the Upcoming strip's Run now is a small secondary button), so low-key actions no longer look like plain text or like links.
- **A design-system text field, `.dsField()`** (`Scout/Utilities/DSField.swift`). Settings and onboarding fields now draw a keyboard focus ring and a disabled look that matches disabled buttons.

### Changed
- **One pill, one filter chip and one tag** (`Scout/Utilities/DSChip.swift`; design-system v2). Status pills (proposals, wishlist items and their priority, session states, on-miss policy, updates, run protection, Health risk, the menu-bar urgent count) are `DSPill`: a capsule wash in the tone's colour with a hairline, mixed-case text in the tone's ink. "Running", "pending" and "in progress" use a new readable blue instead of the slot-type blue, which was too faint to read. Error text is a little lighter in dark mode everywhere, so it stays readable on an error pill inside a card, and the Urgent pill's text is a darker (light mode) or lighter (dark mode) urgent red for the same reason. The Upcoming strip's Run now is a small secondary button, not a quiet one. Filter chips on Action Items, Schedules, Sessions and the topic board look and behave the same: raised paper with a hairline, inverted when selected (Action Items used a pressed look, the topic board an outline), with hover, pressed, disabled and keyboard-focus states. Source, link and data tags on cards are one boxed `.dsTag`. The Knowledge Base editor's Save is the primary button, and the topic-board legend now shows keyboard focus.
- **One banner** (`Scout/Utilities/DSBanner.swift`). On battery, connector alerts, run health, Schedules' "changed outside the app" and "unsaved edits were dropped", the KB editor's "changed on disk", a run's protected-file notice and the diagnostics review notice share one look: a rounded wash of the tone (info, warning, error), its symbol, the text in the regular inks, the first action as the primary button, and a Dismiss × where it can be dismissed. A critical connector alert is now the error banner rather than a solid red bar (the whole banner still opens the details), and the Control Center's banners stack with even spacing.
- **Cards draw their own states** (`editorialCard` in `Scout/Utilities/DesignSystem.swift`). Task, board, session, schedule (list and timeline), wishlist, Preamble, topic, Settings and menu-bar cards use the one card. Selected is the same accent outline everywhere (it was a wash, an ink outline, a type-coloured ring or a leading bar, depending on the page). Schedule, session and Preamble cards, which are clickable as a whole or by their header, darken their hairline on hover and show keyboard focus, and the coloured left edge is one 3 pt bar. The timeline's slot cards lose their drop shadow.
- Guard tests (`ChipStyleGuardTests`, `BannerStyleGuardTests`, `CardStyleGuardTests`) fail on hand-built pills, chip boxes, status washes, banners and card chrome, and the contrast test now checks every pill tone and banner tone in light, dark and both Increase Contrast modes.
- **Text uses nine type roles instead of 26 point sizes** (UI audit #104). Every label, title and line picks a role (`DS.font(.caption)`, `.body`, `.headline`…), and two roles are new: `micro` (9 pt, for badges) and `hero` (22 pt, for large figures and sheet titles). Most text moves by half a point or less. Section titles that were 14 or 16 pt are now 15 pt, and the few 20 and 24 pt titles are 18 and 22 pt. A guard test fails on any new size-based font call.
- **A colour means one thing** (UI audit #107). The urgent red now marks only Urgent: the topic board's "Mine" and the Sessions "needs you" state use a new cobalt "waiting on you" colour, and the Knowledge Base's Issues notes get their own lime, each clearly apart from its neighbours. The on-battery banner, run-feedback errors and the run detail's status dot, tool names, file sections and log highlights use the design-system colours instead of the system ones. A guard test keeps the red and the system named colours out.
- **Monospace is for data, not sentences** (UI audit #108). The Now strip's run lines, the Upcoming strip's subtitles, the usage card's labels and messages, the heatmap legend, the connector banner and about 15 other lines are set in the regular sans voice. IDs, paths, commands, logs and times stay monospace.
- **Every button outside menus and alerts uses a design-system style.** Add item, custom snooze, the Knowledge Base's rename and new-note sheets, the Doctor and Diagnostics windows, run feedback, the run and session detail actions, the diff and log toolbars and the PR-check problems popover all moved off system push buttons, and each sheet's default action is the filled primary button. Settings actions that read as plain text (Run protection, delegate copies, the engine update, Health's Mark reviewed) are buttons now; turning write protection off is red. Menus and alerts keep the system buttons.

## [0.18.18] - 2026-11-19

### Added
- **Settings ▸ Agent copies** (#550): each delegate mirror (a filtered copy of the vault one of your own agents
  reads off this Mac) with its GitHub repository or folder, when it last synced, why a sync was refused, what
  the copy held (including the files left out as agent config), and a warning when the link state isn't
  signed by this Mac. Preview and Sync now run the engine's own `scoutctl delegate preview` and `delegate sync`;
  linking, unlinking, deploy keys and re-signing stay in Terminal, and the card reads no key, token or state
  file itself. Hidden until the engine reports a delegate. Reads `scoutctl delegate status --json`
  (`ScoutTests/Fixtures/delegate-status.json` is its contract copy).
- **Action Items works from the keyboard** (`Scout/ActionItems/ActionItemsKeyboard.swift`, UI audit #50). In the List, ↑ ↓ Home End move a highlighted current card, Return or Space opens and closes it, ⌘↵ marks it done and Esc lets go. A click on a card makes it current, and a click on its header gives the list the keys. They act only while the list itself has focus, so Return or Space typed into a comment stays in the comment. The current card follows its own task when a write renumbers the list. Right-clicking a card offers Mark Done or Reopen, Snooze, Expand or Collapse, Copy and Copy As; the writes are off while the engine check fails, like the card's buttons.
- **Schedules rows answer the arrow keys** (`Scout/Schedules/SchedulesMasterTable.swift`, UI audit #57). In the Table and Cards views, a click on a schedule gives the list the keys, and ↑ ↓ Home End then move the selection and scroll it into view (in Cards, in reading order).
- **Knowledge Base: find in a note, and a tree you can drive from the keyboard** (`Scout/KnowledgeBase/Views/KBFind.swift`, `KBTreeView.swift`, UI audit #77). ⌘F finds in the open note: Rich and Source get the system find bar, and Read (the web reader) gets a find bar with ⌘G and ⇧⌘G. ⇧⌘F searches every note, as ⌘F does when no note is open. In the tree (a click gives it the keys), ↑ ↓ Home End move and open notes, → opens a folder and steps into it, ← closes it or steps out, and Return toggles a folder; a note opened from a link or search opens the folders that hold it. Source mode is now a plain text view of its own, since `TextEditor` has no find bar on macOS.
- **Runs that ran without write protection are marked** (UI audit C9, part two). In the Control
  Center's run list, a run whose ledger row says write protection was off, unavailable or failed gets an
  "Unprotected" badge, and its run detail says why. A run whose post-run check found a protected file
  it had changed gets a red "File put back" badge (both badges when both happened), and a red "Scout put
  the protected file back" block in its detail naming that run's own restoring commit, with "Show the
  change" opening it in the Diff tab (or, when Scout couldn't put it back, what to do). A run whose
  protected files couldn't be checked gets "Files not checked". All of it comes from the run ledger,
  never from the log.
- **The Health page ranks Scout's engine warnings by risk, and you can mark one reviewed** (UI audit R13,
  #505). Each warning shows "High risk", "Medium risk" or "Low risk" and why, highest first. "Mark
  reviewed" hides a warning from every count until its files, their content or its text change; reviewed
  warnings are listed under "Reviewed", with "Show again". Warnings about run protection itself (the
  privacy check's counts, write protection) have no "Mark reviewed": they always count. Only you can
  review: Scout keeps reviews outside the vault, where scheduled runs can't write.

### Changed
- **The main window can be narrower: 1070 × 640, down from 1100 × 640** (`Scout/Shell/MainWindowSize.swift`, `ScoutApp.swift`; UI audit #8/#98). 1070 pt is the narrowest width at which every page still lays out with the sidebar open. The Sessions header beside a selected session sets the limit. The layout tests now read the same constant, so they check the size the window allows. With a note and its Links/Graph panel open near that width, the Knowledge Base tree narrows (never below 200 pt) so the editor keeps its 380 pt.
- **Pending proposals say whether and when they apply by themselves** (`Scout/Proposals/Views/ProposalCardView.swift`). A `Pending (auto-apply after <date>)` card reads, for example, "Applies automatically after Nov 20, 2026 unless you decline it." The date was parsed but never shown, and it now comes only from an `auto-apply after` clause that opens the status's note, so "do not auto-apply after <date>" doesn't count. A bare `Pending`, the form for governance and safety changes, says it waits for your approval and is applied only after you approve it. A declined proposal's pill now reads "Declined", the button's word, instead of "Rejected"; the file still records `Rejected`. Approve and Decline use the design-system button styles.
- **The Board view says it is an overview** (`Scout/ActionItems/Views/BoardView.swift`). A line above the columns says to use the List to mark tasks done, snooze them or comment, with an Open List button. Linear, GitHub, Slack and Knowledge Base references on board cards open when clicked; they were plain text.
- **The Topics board builds topics a page at a time** (`TopicWindow`), with "Show N more" and a "Showing 15 of 40 topics" line, and rebuilds only when the day, the filter or the search changes, not on every redraw. Search and the legend filter still cover every task.
- **Done, On hold, Parked and Archived are explained** (`Scout/Utilities/PlainLanguage/Glossary.swift`). They are in Help ▸ Scout Glossary and show as tooltips on the Recently Completed, Parked and archived rows, and the Topics board's On hold group and Done list.
- **Only one menu item says "Launch Claude Code"** (`Scout/ActionItems/Views/LaunchClaudeMenu.swift`). The terminal item, "Launch Claude Code (Auto)", opened a different app from the button of the same name. It is now "Open in a terminal → Claude Code", like its Terminal.app and iTerm2 siblings.
- **Settings is one window, in tabs** (UI audit R11, #10, #82). Settings was both a sidebar page and the ⌘, window, and one scroll about nine screens tall. It is now only the ⌘, window, split into General, Engine, Runs, Action Items, Advanced and Updates. The sidebar's Settings row opens it, still showing the update count and the attention mark, and every "Open Settings" button and link opens it on the right tab. The Go menu keeps ⌘1–⌘9 for the nine pages; Settings is ⌘,.
- **Folder and program paths are chosen, not typed** (#82). The Scout folder, the Proposals, Wishlist and Research folders and the `claude` program each have Choose… and Use Default, and a path that no longer works says why. A path can no longer be typed in relative form, which Scout either ignored (the Scout folder) or read from the wrong place. The `claude` program is stored as a full path. A chosen Scout folder says when it has no `scout-config.yaml`, or when scheduled runs still use another folder; Scout never re-points scheduled runs by itself.
- **One word for the vault: "Scout folder"**, as in the glossary, across Settings, setup, health and error messages. The Model card says "schedule" instead of "slot", and the Control Center's next-run line reads "Starts in 3 hours" (or "Due now") instead of "· dispatcher armed".
- **The Glossary, Doctor and Export Diagnostics windows are listed once**, in the Help menu, no longer in the Window menu too.

### Fixed
- **A long run that is still working no longer shows "Didn't finish"** (`Scout/Services/SessionLogService.swift`). A run with no finish line used to be marked orphaned once it was older than its type's cutoff, counted from its start. Consolidation's cutoff is 20 minutes, so a healthy 23-minute consolidation showed "Didn't finish" (and could send a "stopped without finishing" notification) while it was still working. The cutoff now counts from the run's last sign of life, its log's modification time, so a run whose log goes quiet past the cutoff still shows "Didn't finish". On a vault linked to Agnes, the runner's lease keepalive writes a log line about every five minutes, so a live run stays "Running". On an unlinked vault, nothing writes the log while Claude works, so a long run there can still show "Didn't finish". That is never sooner than before. The once-a-minute sweep and the file watcher both read the log's modification time.
- A run notification now picks up the reason the run ledger adds a moment later, even when both land within milliseconds. When the ledger turns it into something you didn't ask to be told about (a success, a routine skip, or a usage limit with that toggle off), Scout takes the notification and its Run again back; when the ledger turns a quiet outcome into a failure, it notifies.
- A Run again from a notification that Scout's engine refuses now posts a notification that says why.
- "Install wake schedule" no longer waits forever on `pmset -g sched`. It says when Scout couldn't check, and no longer takes an unrelated wake time as confirmation.
- The pretty log view cuts a single line over 64 KB; Raw still shows all of it.
- **The Control Center tells one story about runs** (UI audit R10). The Today tile, the activity
  heatmap and Signals count failed runs the same way, and a routine skip shows amber, not as a red ✗.
  A day picked on the heatmap shows as a removable chip.
- **Signals point to the right place.** The usage-limit warning appears only when Scout's engine says a
  run hit the limit, and failed runs link to the Health page with their reason.
- **Long logs and diffs scroll smoothly**: they are drawn in pieces as you scroll.
- **Connector alerts are red only when a connector is down**, and **Acknowledge all** clears them. The
  connector health table names its columns by when each run started.
- **Failure notifications say why and offer Run again**, which reruns that run's own schedule. A
  notification updates in place when Scout learns more about how the run ended. Usage limits, skips,
  and runs not started by a schedule don't get Run again.
- **Install wake schedule asks first and says what happened**, with a command to copy when macOS needs
  an administrator. The menu-bar panel no longer cuts off the urgent count or the last run's time.
- **Done's "⌘↵" now works, and keycaps come from the keys views bind** (`Scout/Utilities/AppShortcut.swift`, UI audit #42). Done showed "⌘↵" with nothing bound. ⌘↵ now marks the keyboard-current action item done, and sends or saves a comment while its editor has focus; the two never bind at once, and Done leaves ⌘↵ alone while the search field has focus. A button's keycap and a tooltip's "(⌘.)" are built from the same `AppShortcut` value the view binds, and `ShortcutLabelGuardTests` fails on a keycap typed into a string by hand.
- **The Go menu's numbers follow the sidebar** (`Scout/Shell/GoCommands.swift`). Health had no shortcut, so Sessions was ⌘2 although it is the third row. Now ⌘1–⌘9 are the nine rows in order, Health is ⌘2 and Knowledge Base ⌘9; Settings keeps ⌘, from the app menu.
- **Renaming a knowledge-base note no longer breaks the links to it** (`Scout/KnowledgeBase/Models/KBLinkRewrite.swift`, `KnowledgeBaseFileWriter.swift`, `Views/KBEditorView.swift`; UI audit #75). The Rename sheet says how many `[[wikilinks]]` in how many notes point to the note, with "Update N links in M notes" on by default. Turning it off says how many links will stop working.
  - Only the name in each link changes. An alias, a heading anchor, an explicit `.md`, a folder path and the table-cell `\|` form stay as written. The note's own links to itself are updated too.
  - When more than one note has the old name, a bare `[[name]]` can't be told apart, so it's left as it is and the sheet says how many there are. When another note already has the new name, the sheet warns that its links may switch, and a bare link is written as a path.
  - Each linking note is re-read just before it's written, and written only if it still holds what was read. A note with unsaved edits in the app, one that changed meanwhile, or one that can't be read or written is left alone, and named afterwards with the reason.
  - The rename and every rewritten link land in one commit and one Edit ▸ Undo step. Undo works as long as none of those notes has changed since. If the commit fails, for example while a scheduled run holds git's lock, the undo step and the list of notes left alone are still there, next to the commit error.
  - Markdown links (`[text](note.md)`) aren't changed.
- **A note keeps being a note when its new name has a dot** (`Scout/KnowledgeBase/KnowledgeBaseFileWriter.swift`). Renaming a note to `acme.com`, `vue.js` or `v2.1` used to create a file with no `.md`, which dropped out of the knowledge base. It now becomes `acme.com.md`. A note's name also can't contain `#`, `|`, `[`, `]` or `^`, since links use those characters, and the sheet says so as you type.
- **A failed rename keeps the sheet open** (`Scout/KnowledgeBase/Views/KBEditorView.swift`). The typed name stays, with the reason under it. Before, the sheet closed behind a "Couldn't save" alert.
- **Knowledge-base health groups dangling links by the note that holds them** (`Scout/KnowledgeBase/Views/KBStatsView.swift`, `Models/KBGraph.swift`; UI audit #73). The section heading reads, for example, "40 dangling links in 3 notes" instead of listing every link, and each row shows the note (click to open it), its count and its first few missing targets, with the note holding the most broken links first. Each health and insight figure has a one-line explanation of what it means and what to do about it.
- **The Knowledge Base says it's loading instead of going blank** (`Scout/KnowledgeBase/Views/KnowledgeBaseView.swift`, `KBOverviewView.swift`; UI audit #76). While the first scan runs, the tree and the overview show "Loading notes…", where the tree used to be empty and the header read "0 notes · 0 links" over a map saying "No notes yet". Coming back to the page keeps the tree on screen while it rescans, where it used to blank it each time.
- **Session cards name their state** (`Scout/Sessions/Views/SessionCardView.swift`, `SessionStatePill.swift`; UI audit #35). Each card on the Sessions board starts with its state in words and a symbol of its own, such as "Needs you", "Running" or "Parked", beside its age. Before, a 3 pt coloured edge was the only sign, which didn't help anyone who can't tell the colours apart.
- **An empty Sessions page says why** (`Scout/Sessions/Models/SessionsLayout.swift`, `Views/SessionsBoardView.swift`, `SessionsView.swift`; UI audit #37). A first run with no sessions now reads "No Claude Code sessions yet", where it used to say "No sessions match these filters." When the view options hide every session, the page says so and names only the options that are still off. With both on, it says the sessions finished longer ago than the recently-done window. Filters that match nothing get a "Clear filters" button. The table view shows the same message instead of an empty grid.
- **New notes follow the rename rules** (`Scout/KnowledgeBase/KnowledgeBaseFileWriter.swift`, `Views/KnowledgeBaseView.swift`). A new note named `acme.com` is now `acme.com.md`; before, it got no `.md` and didn't show up. Names with `# | [ ] ^`, or starting with a dot, are refused for new and renamed notes, with the reason shown as you type.
- **The Rename sheet warns when the note's own links won't be updated** (`Scout/KnowledgeBase/Views/KBEditorView.swift`). That happens while the note has unsaved edits. A failed commit's message also now ends its sentence before "Edit ▸ Undo".
- **Schedules speak plainly, and Run now and Save show their progress** (UI audit R8, findings #55, #56, #58; `Scout/Schedules/SlotDraft.swift`, `Scout/Schedules/SlotEditForm.swift`, `Scout/Schedules/SchedulesView.swift`). Field errors use the form's own names ("Wait between runs can't be less than 0 minutes", "Catch-up window must be at least 1 hour", "Script can't be empty") instead of "Runner", "Cooldown" and "Missed window". When Save is off because of a field, the reason shows under the buttons, including one in the collapsed Advanced group. Save shows "Saving…" and locks the form until it finishes. Run now shows "Starting…", and a run that doesn't start gets a banner with the engine's words under Details; before, the page said nothing. When the schedule can't load, scoutctl's output also moved behind Details.
- **A schedule's time is a time picker, and a new schedule can't take an existing name** (#58). The picker follows your clock format and always writes `HH:MM`, so "8:00" without a leading zero can't be typed any more. A new schedule named like an existing one is refused in the form, and the save path refuses any write with two schedules under one name: the engine keeps only the last of two, so the other was silently replaced. Names the schedule file would read as yes, no or empty (`yes`, `no`, `on`, `off`, `true`, `false`, `null`) are refused too.
- **The Schedules timeline shows one day at a time** (#60; `Scout/Schedules/SchedulesTimelineView.swift`). It opens on Today, with a picker for each weekday and "Every day". A weekday-only schedule no longer appears on Saturday. Today follows each schedule's own time zone, as the engine does, and rolls over at midnight. The "now" line shows only on Today, Every day and today's weekday.
- **The Schedules page follows schedule.yaml** (#61; `Scout/Services/ScheduleEditService.swift`). When the file changes outside the app (by hand, a sync, another tool), the page reloads it within a second. Unsaved edits are kept: an open form keeps your values, takes the file's values for fields you didn't touch, and names any field changed on both sides. A reload waits for a save in progress, and the app's own saves don't trigger a second reload. A save that lands just after a reload keeps the change it brought in: your edit is applied to the schedule as it is now, and a field changed on both sides stops the save with the "changed outside the app" notice, which stays until you act on it.
- **Topics: a legend filter no longer pins every topic open** (`Scout/ActionItems/TopicBoard/TopicBoardView.swift`, `BoardExpansion.swift`). Topics still open when you pick a state, but their chevrons work again: a topic you close stays closed until the filter changes. The × on an Inbox or Loose ends entry is always drawn, faint until hovered, and its tooltip says Edit ▸ Undo can usually bring the entry back.
- **Settings ▸ Action Items ▸ Done range now changes the Topics board** (`TopicBoardView.swift`, `ActionItemsView.swift`). The board kept its own copy of the range, so the setting did nothing. Both now read and write `actionItems.topics.doneRange` in `scout-display.json`; clicking the range above the Done list changes the setting too. A range picked on the board before this update moves into the profile once, unless Settings already holds a different one. If saving fails (permissions, a full disk), the old range is kept and the next launch tries again.
- **An older day's Topics board shows that day as it stood** (`TopicBoard.referenceDate`). Snoozes and the Done list's "today" and "yesterday" were judged against the real today, so a task snoozed to the next day looked active. They are now judged against the end of the displayed day.
- **Snooze presets count from the real today** (`Scout/ActionItems/Views/SnoozePopoverView.swift`, `SnoozeDates`). On an older day's file, "Tomorrow" counted from that file's day was already in the past.
- **Proposal statuses are read the way dreaming runs write them** (`Scout/Proposals/Models/ProposalStatus.swift`). A leading emoji or `**` no longer hides the status word (`✅ Approved (…)`). `Superseded`, `Withdrawn` and `Obsolete` count as resolved, and `Partially applied` as applied. A status Scout still doesn't recognise used to be filed under Resolved, out of sight. It now stays with the undecided ones and counts toward the sidebar badge. Its card says Scout doesn't recognise it and to read the proposal first, and Approve is not the primary button there.
- **Comments are signed with your name, not "user"** (UI audit #85). Setup's "About you" name now becomes the comment byline, unless one is already set in Settings. While no name is set, Settings ▸ General ▸ Your name says comments are signed "user", and the comment box links there. A cleared name falls back to "user" instead of an empty byline.
- **Settings ▸ Engine shows its work** (#84). "Check now" shows a spinner and "Checking…" until the doctor answers. "Copy /scout-update" reads "Copied" for a moment, and both are announced to VoiceOver. When macOS refuses the "Launch Scout at login" change, Settings says so instead of only flipping the switch back.

## [0.18.17] - 2026-11-18

### Added
- **One set of button styles: the start of design-system v2** (UI audit card R6, #105; `Scout/Utilities/DSButtonStyle.swift`, `Scout/Utilities/DSPalette.swift`, `Scout/Utilities/PlainHitButtonStyle.swift`). `.dsPrimary` (filled accent), `.dsSecondary` (raised paper with a hairline), `.dsLink` (accent text) and `.dsDestructive` (red label), each at a regular or small size. The style draws the font, colours, padding and the disabled, pressed and keyboard-focus states, so a disabled button looks disabled the same way everywhere. Every label-on-fill pair is in `DS.ContrastPairs`, so `ContrastPairsTests` checks it in light, dark and Increase Contrast. `ButtonStyleGuardTests` flags new system bordered/link buttons and accent buttons hand-built from `.plainHit`; an icon button or chip marks its line `// ds-guard: hit area`. `.plainHit` stays for hit areas (chips, segments, rows, icon buttons).
- **The Knowledge Base tab, rebuilt around a map you can explore** (`Scout/KnowledgeBase/Web/*`, `Views/KBMapWebView.swift`, `Views/KBReaderWebView.swift`, `Views/KBOverviewView.swift`, `Models/KBMapPayload.swift`, `Models/KBReaderDocument.swift`). The map and the note reader now run in a `WKWebView` from pages and scripts bundled with the app (d3-force, markdown-it, DOMPurify, highlight.js; versions and licences in `Web/KB-WEB-LICENSES.md`). Nothing is loaded from the network, and both pages carry a content-security policy.
  - **The overview is the map.** A slim header (note and link counts, quick links to the hub notes, a Map | Health switch) sits over a full-page map of every note, not 40 of them. Notes are coloured by type, and the types now follow the vault's layers: Topics, Sources, Personal, Logs and Audits joined People, Projects, Issues, Channels, Ontology and Research, so most of the vault is no longer one grey "Other". Ontology moved from the dreaming violet, which read the same as People's purple, to indigo. Each type settles into its own region, and the legend's counts hide or show a type (⌥-click shows only that type). Search (`/`) ranks matches, lights them up on the map and flies to the one you pick. Hovering a note lights its links; clicking selects it and opens a side card with its type, folder, link count, when it changed, a summary, its connected notes and Open note. "Only its connections" lays a note's direct links out on rings around it, one ring per type. Freshness colours notes by how recently they changed. A hub's hundreds of links show only when it's hovered or selected, so they don't bury the rest. The layout is seeded from each note's path, so the vault lays out the same way every time, and the settled layout is kept while the app runs, so the map reopens where you left it. Pinch or ⌘-scroll zooms, two-finger scroll pans, double-click opens a note. VoiceOver gets a list of the 60 best-connected notes; Reduce Motion lays the map out before showing it and turns off the moving link dots. The vault-health report moved to the Health switch.
  - **A note's Graph tab uses the same map**, centred on the note, with "Show on full map" to open the overview with it selected.
  - **Comment on any text you select.** In Read mode, select anything — part of a sentence, a table cell, a list item — and a Comment button appears (or press ⇧⌘M). The comment is saved as a Scout marker that quotes the passage, `//==<< on "passage": comment >>==//`, on the line after the block it's in: indented inside a list item, `>`-prefixed inside a quote, after the whole table or code block, so none of them is split. The quoted passage stays highlighted in the note, and hovering a comment highlights its passage. Comments used to be possible only from a hover button under a whole block, never on tables, and said nothing about which words they meant.
  - **Notes render properly.** markdown-it replaces the line-by-line renderer, so wrapped and nested list items, code inside lists, `<details>`, task checkboxes (click to tick), callouts (`> [!note]`) and highlighted code all render, and long tables scroll sideways. Frontmatter and the `**Last updated:**` header fold into one "Properties & history" box under the title. Links to notes that don't exist show as missing; ticket ids still open in Linear.
  - Editing in place works as before, now with the web reader: double-click a paragraph, heading, list item, quote, code block or table cell; each keystroke goes into the note's draft; Done, Esc and ⌘↩ close the editor, Discard puts the block back, ⌘S saves.

### Changed
- **Buttons across the app use the new styles** (R6, #105). The problem banner (`ProblemView`), undo and write-problem toasts, Schedules (+ New, Save, Revert, Run now, Delete, Retry, Add schedule, the "changed outside the app" banner), Settings ▸ Budget's Save, Settings ▸ Updates, Action Items (Previous day, Today, Copy, the topic prompt box, Open note), the menu-bar panel's Open and fix buttons, Sessions' PR Open, Wishlist and Research cards' Show more, onboarding and the engine upgrade sheet. Disabled Save and + New now look disabled (they used opacity, or nothing). The topic prompt's Send is the accent, no longer the urgent red. The rebuilt Knowledge Base's Retry, Reload, overview crumb and "Show on full map" and the run detail's Errors tab use them too.
- **CI runs the Xcode 27 ScoutTests leg on pushes to main, no longer on pull requests** (`.github/workflows/app-ci.yml`). The org gets five macOS runners at once on GitHub's free plan. On a PR, this non-blocking leg held one of them while the required ScoutTests job queued behind it, for up to 29 minutes. Every app change still runs on Xcode 27 once it merges.

### Fixed
- **Sessions: Resume opens the session's own folder, and the window doesn't hang while it opens** (UI audit card R4, findings #32 and #36; `Scout/Sessions/SessionResume.swift`, `Scout/Sessions/SessionsFormat.swift`, `Scout/Sessions/Views/SessionDetailView.swift`, `Scout/Utilities/ClaudeLauncher.swift`). `claude --resume` finds a session only from the folder it ran in. Resume now takes that folder from the session's transcript (the index's transcript path, else a search of `~/.claude/projects` by id, as Action Items does), then the index's folder. When the session's own folder is gone it resumes from the project folder and says so under the buttons; when neither exists it says which folder is missing and launches nothing. It used to fall back to the home folder, where Claude never finds the session.
  - Finding `claude` through a login shell, asking tmux for a session and reading the transcript now run off the main thread. Resume shows "Opening…" with a spinner and ignores a second click meanwhile. Action Items' Launch Claude, Resume and the board's prompt box use the same async launcher, and they too ignore a second click while a launch is under way, which used to open two terminals.
  - Copy handoff says "Copied" for two seconds. A disabled Resume says why in its tooltip.
- **Ghostty launch failures are shown, not just logged** (finding #38; `Scout/Utilities/GhosttyLauncher.swift`, `Scout/Utilities/ClaudeLauncher.swift`, `Scout/Utilities/LaunchFailureAlert.swift`, `Scout/ControlCenter/Detail/DiffViewer.swift`). A missing Ghostty, macOS refusing to open it or bring it forward, and System Events refusing keystrokes now reach an alert instead of the system log. When a permission is the cause (Accessibility for Ghostty's new tab, Automation for Terminal or iTerm2), the alert names the pane and has an "Open System Settings" button that opens it. This covers Resume, Launch Claude (whose other errors stay inline on the card) and "Open full diff in Ghostty".
- **A folder name can no longer run a command when Claude opens in a terminal** (`Scout/Utilities/ClaudeLauncher.swift`, `Scout/Utilities/GhosttyLauncher.swift`). The commands for Terminal, iTerm2, a new Ghostty window and a Ghostty tab put the folder and the `claude` path in double quotes, where `$(…)`, backticks and `$VAR` still run. A folder named `proj$(…)` ran that command on Resume or Launch Claude, and any `$` in a folder name sent `cd` to the wrong place. Both are now single-quoted, as the custom command already was; a trailing `\` no longer breaks the Ghostty tab's line either. Tests run each command through the shell on a folder whose name holds `$(…)`, backticks, `$HOME`, quotes and a trailing backslash, and check it lands in exactly that folder.
- **Sessions: "Now" cards aren't repeated in their project's lane** (finding #34; `Scout/Sessions/Models/SessionsLayout.swift`, `Scout/Sessions/Views/SessionsBoardView.swift`, `SessionCardView.swift`). Every needs-you and running card used to show twice. A lane now holds only the cards that aren't in Now, so a project whose sessions are all in Now has no lane; each Now card names its project instead. The table is unchanged.
- **Sessions: two projects with the same name can be told apart** (`Scout/Utilities/PlainLanguage/DisplayName.swift`, `Scout/Sessions/Models/SessionsLayout.swift`). Two lanes could both read "Scout". `DisplayName.projectNames` gives projects that share a name the shortest end of their folder path that differs, with home as `~`: "Scout (~/Scout)" and "Scout (code/Scout)". The lanes, the project menu, the table, the detail pane and the handoff all use it. Search still matches the plain name.
- **Sessions: "PR check: 2 problems" opens the problems** (`Scout/Sessions/Views/SessionsHeader.swift`, `Scout/Sessions/Views/PRCheckProblemsView.swift`). The PR half of the header's freshness line is a button whenever the PR check had a problem. It opens a list of every pull request Scout couldn't check, with when it last checked, "Check again" and "Copy details". The errors used to be only in a tooltip.
- **A run that hit Claude's sign-in race says so** (`Scout/Utilities/PlainLanguage/DisplayName.swift`, `Scout/Utilities/PlainLanguage/Problem.swift`, `Scout/Help/DiagnosticsScrubber.swift`). The engine files a run that started while another Claude Code process was refreshing the sign-in as `failure_class: auth_race`, where it used to be `unknown`. The Health page called it "an error Scout doesn't recognise". It now reads "Claude login was busy", says the login is fine, and shows as a warning, like a network problem: the run is retried. Diagnostics keep the value.
- **Onboarding reads as a first-run flow for a new owner** (R6, #87–#91; `Scout/Onboarding/OnboardingView.swift`, `OnboardingViewModel.swift`, `EngineUpgradeSheet.swift`).
  - Continue, Open Scout and Retry are real primary buttons that look disabled when they are (#87). Return moves on where Continue only moves on. Where it installs the engine or creates the Scout folder, the button says so ("Install engine", "Create Scout folder") and takes a click, so Return in a text field can't set up the Mac.
  - The last step says "Everything checks out", "Ready, with 2 things to look at later" or "Something needs fixing before the first run", with what to do next. The health check's own lines are under Details, no longer "Health: yellow" over a monospaced dump (#88).
  - Each step has a name and a count ("Step 3 of 7 · Install the engine"). Progress uses symbols with a spinner and spoken states, not ○ ✓ ✗. A failed step shows its whole log, selectable, with Copy details. A broken engine is titled "Repair Scout" and says why setup runs again (#89).
  - The Scout folder has a Choose… folder picker, and the time zone is a picker, not free text. The two budget fields move from Connectors to About you, under "Spending limits", named as Settings ▸ Budget names them ("Limit per run", "Daily budget") (#90).
  - The engine upgrade sheet, which opens on its own at launch, says why and that it usually takes a minute or two, shows a spinner on the running step, and on failure offers Copy details, Later and Retry (#91).
- **A failed update check says what went wrong** (R6, #92; `Scout/Shell/UpdatesSettingsSection.swift`). Settings ▸ Updates shows the checker's own message ("Couldn't check the latest plugin version: HTTP 404 from …") under the row, not only "Couldn't check".
- **"Update available" in the menu-bar panel opens Settings at Updates** (R6, #93; `Scout/Shell/MenuBarExtraContent.swift`, `Scout/Help/HelpCommands.swift`, `Scout/Shell/SettingsView.swift`), not at the top of Settings. The Engine-only scroll request now takes any Settings section.
- **A run started in the same minute as another shows as its own run** (`Scout/Services/SessionLogService.swift`, `Scout/Models/Run.swift`, `Scout/Services/ClaudeSessionService.swift`, `Scout/ControlCenter/Detail/FeedbackTab.swift`). The runners now give a later run in the same minute its own log, `<stem>-YYYY-MM-DD_HH-MM-SS-PID.log`, and the app reads it.
  - A run with a minute-named log keeps the id it always had, so saved feedback still matches. A seconds+PID log gets an id with its seconds and PID, and its own feedback file.
  - The run ledger's status reaches each of the two runs from its own row.
  - A skipped run gets no Claude session and no cost. It used to pick up the session and cost of the run it was skipped for, started the same minute.
- **A lock skip no longer marks the running session as orphaned** (`Scout/Services/SessionLogService.swift`). A later run of the same type that finished counted as proof that an earlier `.running` run had died, and a run skipped on the session lock counted too, although it is proof of the opposite: the runner skips there because the lock is held. This happened before unique log names whenever a lock skip landed in a later minute. Lock skips no longer count. Every other skip (budget, privacy checks, write protection, agent runtime, writer lease, redundant) happens after the runner took the lock, so it still counts, as does a later run that succeeded, failed or timed out.
- **The Research tab loads again when an item's `status:` carries a comment** (`Scout/PerFileItems/PerFileItemParser.swift`, `Scout/PerFileItems/Models/PerFileItem.swift`, `Scout/PerFileItems/Views/ItemStatusPill.swift`, `Scout/PerFileItems/Views/PerFileItemCardView.swift`, `Scout/PerFileItems/Models/MarkdownBodyBlock.swift`). On a real vault the tab showed only an empty grey box. A retired research item read `status: done   # retired …`; the app took the whole line as the status, an unknown status counts as active, so the done 220 KB item was listed. Its status pill showed the full comment on one line and pushed the card wider than the window, and the card built all 220 KB of its text.
  - `status`, `priority` and `date` now drop a YAML inline comment (a `#` at the start or after a space). A quoted value keeps its `#`: `"done # pending review"` is not `done`, so the item stays active. Text after a closing quote is a comment (`"done" # retired` is done), and single quotes now count as quoting. Free-text fields such as `title` and `source` keep their `#`, so `Pattern #197` and `C#` read as before.
  - The engine reads a status as its first word. The two agree on plain values with or without a comment. They differ on a value that is only a comment (`status: # TODO`: open here), a status with a space (`in progress`), and quoted values. Tests pin both the cases where they agree and these differences.
  - The status pill shows at most 24 characters; the full value is in its tooltip and what VoiceOver reads.
  - A long card builds only the text it shows: about 1,500 characters collapsed and 20,000 expanded, with a link to open the file past that. Clipping alone hid the rest but still laid it out. An item's body is now split into blocks once when the file is read, not on every redraw.
- **Fixes for problems the app UI audit's first fixes introduced** (UI audit card R2).
  - **Action Items turns its writes off when the engine check fails, as its banner says** (`Scout/ActionItems/ActionItemsView.swift`, `Scout/ActionItems/Views/TaskCardView.swift`, `Scout/ActionItems/Views/TaskActionsView.swift`). The banner said Done, Snooze and comments "are turned off", but they stayed on and failed one at a time. Every one of them runs the same `scoutctl action-items` command the check probes, so Done, Snooze, Reopen, the comment box and a comment's Edit and Delete are now off while the check fails, and so are the topic board's Rename and Dismiss and the undo and redo of Done and Reopen (`Scout/ActionItems/TopicBoard/TopicBoardView.swift`). Copy and Launch Claude still work. The leftover "check python3 install" toast now points to Settings ▸ Engine.
    - The writes come back without a restart (`Scout/Shell/AppState.swift`). A failed check now reruns after every engine health check, Settings ▸ Engine's Check now included, and when the page opens. The banner also has Try again and Open Settings.
  - **"Open Settings" on an engine problem opens Settings at its Engine section** (`Scout/Help/HelpCommands.swift`, `Scout/Sessions/Views/SessionsView.swift`, `Scout/Shell/MenuBarExtraContent.swift`, `Scout/Shell/StatusBarView.swift`, `Scout/Shell/MainWindowView.swift`). The Sessions banner, the menu-bar panel's status card, the status bar's status cell and the Health page all said Settings ▸ Engine but opened Settings at the top. They now go through the same request as Help ▸ Engine Settings….
  - **Help ▸ Engine Settings… reaches every Settings view** (`Scout/Help/HelpCommands.swift`, `Scout/Shell/SettingsView.swift`). The first Settings view to read the request cleared it, so a second one (the main window's Settings page and the Settings window) opened at the top. The request now only expires, after 2 seconds.
  - **A run held back for safety has its own icon and words** (`Scout/Models/Run.swift`, `Scout/Shell/ScoutStatus.swift`, `Scout/Shell/MenuBarIcon.swift`). A run skipped because the privacy check couldn't be confirmed, or write protection couldn't start, showed the budget skip's pause icon and "Last run skipped", so a problem looked like a non-event. It now shows a crossed-out shield and "Run held back for safety". A run skipped because its agent isn't allowed gets its own no-entry icon and "Run skipped: agent not allowed". Budget, lock and other routine skips keep the pause icon.
  - **Reload in a knowledge-base note asks before discarding unsaved edits** (`Scout/KnowledgeBase/Views/KBEditorView.swift`). The header's Reload, and the Reload on the "changed on disk" banner, threw away a dirty draft without asking. With unsaved edits they now ask, and Esc keeps the edits. With nothing to lose they reload at once.
  - **A schedule the engine rejects shows its check's output only under Details** (`Scout/Services/ScheduleEditService.swift`, `Scout/Services/WriteProblem.swift`, `Scout/Schedules/SchedulesView.swift`). The Schedules error banner printed the validator's raw output on a line under its plain title. The banner is now the shared problem view, with the raw output behind Details and Copy details. A rejected schedule says that nothing was saved, and a validator that printed nothing still leaves its exit code to copy.
  - **Scrolling to Settings ▸ Engine honours Reduce Motion** (`Scout/Shell/SettingsView.swift`).
- **Start, Done, Drop, Reopen and a priority change keep the field's comment** (`Scout/PerFileItems/PerFileItemWriter.swift`, `Scout/PerFileItems/PerFileItemParser.swift`). The app rewrote the whole `status:` or `priority:` line, so `status: done   # retired … — expires reached` became a bare `status: open` and the note on why the status changed was gone. The comment now stays, with the spacing before its `#`: `status: open   # retired … — expires reached`.
  - It uses the parser's rules for `status`, `priority` and `date`. Unquoted, a `#` at the start of the value or after whitespace starts the comment. Quoted, the comment is what follows the closing quote; a `#` inside the quotes is part of the value and is not kept.
  - A comment written right against a closing quote (`"open"# note`) gets one space before it (`done # note`), so it still reads as a comment.
  - A line without a comment is written as before. Free-text fields have no comments to keep: their `#` is content.

- **Every health surface tells the same story** (`Scout/Engine/HealthSummary.swift`, `Scout/Engine/DoctorReport.swift`, `Scout/Engine/EngineSettingsModel.swift`, `Scout/Shell/ScoutStatus.swift`, `Scout/Shell/EngineSettingsSection.swift`, `Scout/Help/DoctorView.swift`, `Scout/Health/HealthPanelModel.swift`, `Scout/Health/HealthView.swift`; UI audit R1). On a real vault the Health page said "Nothing needs fixing", Settings said "35 warnings", and the menu-bar panel and status bar said an amber "Ready" with no reason. One shared list of issues, worst first, now feeds all of them, with one count.
  - A run that failed today keeps the Health page, Settings and the panel amber until its schedule finishes a run (the engine's new `runs.failed_today`), even when a later run of another schedule finished.
  - Warnings the engine groups (`warning_groups`) are one line, such as "34 vault scripts read the knowledge base directly, without Scout's privacy labels", with the files behind "Show all 34 files", in Settings, the Doctor window and the Health page.
  - The panel and status bar read "Ready · 2 warnings", and the panel's second line names the worst one. The Health page's headline carries the same count and lists the engine's own warnings under "Scout's engine". Settings no longer says "Healthy" beside scheduled runs that need fixing.
- **The Today tile's cost matches the usage card** (`Scout/ControlCenter/NowStripView.swift`; UI audit R1). It added up a per-run placeholder and read "cost $0" next to "≥$42" in the usage card and status bar. It now shows today's figure from `scoutctl budget usage`, "unknown" or "≥" when runs reported no cost, and "—" until the summary loads. The tile loads the summary itself, so it fills in even when a side panel hides the usage card, and its run count uses the same day as the cost (the vault's).

- **"Run again" re-runs the run's own schedule** (`Scout/ControlCenter/RunDetailView.swift`, `Scout/Models/Run.swift`, `Scout/Services/SessionLogService.swift`). It used to fire one default schedule per run type, so an evening consolidation re-ran the morning one, and a schedule made in the app couldn't be re-run at all (UI audit #19). Each run now takes its schedule from its run-ledger row.
  - A run with no schedule to fire has "Run again" turned off, with the reason beside it. That covers a run started outside the schedule, a run a connector-event trigger started (its ledger row now says `trigger: "event"`; its slot is the skill it ran), and an old run with no ledger row.
  - The confirmation names the schedule, and a failed start shows under the buttons.
  - "Run anyway (ignore budget)" is gone, with the unused `--bypass-budget` argument behind it. It could only fail: the engine's `fire-now` has no budget override.
- **Next up and the Heartbeat schedule include every schedule** (`Scout/Services/ScheduleService.swift`, `Scout/Models/UpcomingRun.swift`, `Scout/ControlCenter/UpcomingStripView.swift`, `Scout/ControlCenter/NowStripView.swift`, `Scout/Shell/MenuBarExtraContent.swift`, `Scout/Shell/StatusBarView.swift`). A schedule made in the app was dropped because its key wasn't in the app's table of default schedules; it now takes its type from the engine's `slot_type` and shows under its own name (UI audit #17). The app also looks a week ahead instead of a day. A weekend briefing or weekly research schedule was missing from Next up on most days, and the "Research isn't scheduled" warnings fired although it was scheduled.
- **The Errors tab finds Python tracebacks and other errors** (`Scout/Services/RunLogErrorScanner.swift`, `Scout/Models/DetectedError.swift`, `Scout/ControlCenter/Detail/ErrorsTab.swift`). It only knew usage-limit patterns, so a run that died on a traceback read "No errors detected." and labels showed the matching regex (UI audit #24).
  - A traceback, chained ones included, is one entry headed by its exception line. So is a command's error box. Error lines (`ERROR …`, `Error: …`, `fatal: …`, `ValueError: …`, shell errors) bring their indented lines with them. The runner's own "… failed …" notes are listed too.
  - Entries have plain labels ("Python error", "Usage limit or API error"). A multi-line error shows all its lines on request, with Copy.
  - A failed run with no recognised error line says so and points at the Log tab.
  - An API error in an error line's indented detail still counts toward the usage-limit signal. Block lines longer than 400 characters are cut.
  - Every log is scanned again once after the update. The parse cache's version went up, so cached scans are thrown away.
- **Wishlist and Research cards render quotes, math and broken bold** (UI audit card R5; `Scout/PerFileItems/Models/MarkdownBodyBlock.swift`, `Scout/PerFileItems/Models/InlineMarkupCleanup.swift`, `Scout/PerFileItems/Views/MarkdownBodyView.swift`). Research cards showed `>` markers on their own lines, LaTeX-style math as `(\ge 1.5)` and stray `**`. The same renderer draws task context notes, which now split a note into blocks once when it's read rather than on every redraw.
  - `>` lines are a quote, with a rule down the leading edge. A callout (`> [!warning] Title`) shows its title, and its rule is tinted by kind: amber for warnings, red for dangers, green for tips. VoiceOver reads the kind, then the title and text: "Warning: Title …", or "Quote: …".
  - Math in `\(…\)`, `\[…\]`, `$$…$$`, and `$…$` holding a command reads as plain text: `≥ 1.5`, `a/b`. A bare `\ge` in prose becomes `≥`. `$…$` follows Pandoc's rule, so prices stay as written ("$5 (p ≥ 0.1) or $10"), and so do escaped parentheses.
  - When `**` marks don't pair up, the last one is dropped if it reads as a cut-off bold span (it touches a word on one side only), so the span reads as plain text. Globs (`src/**/*.swift`), operators (`x ** 2`, `2**8`), kwargs (`f(**kwargs)`) and URLs keep theirs. Inline code is left exactly as written.
  - The Knowledge Base reader is not changed here (Raven-Scout/Scout#677 replaces it).
- **A card's Source line has clickable links** (UI audit card R5; `Scout/PerFileItems/Views/PerFileItemCardView.swift`). The `source:`/`area:` line goes through the inline renderer: wikilinks open like the body's, markdown links work, and a bare `https://` URL is linked, keeping balanced parentheses (`…/Foo_(bar)`).
- **An Action Items update card keeps the time in its headline** (UI audit card R5; `Scout/ActionItems/Models/PreambleSplit.swift`, `Scout/ActionItems/ActionItemsView.swift`). A preamble paragraph without a bold lead was cut at its first `.` or `:`, so "Rewritten by the 09:03 run: …" read "Rewritten by the 09". It now splits only at a `.` or `:` followed by a space, and not at an ellipsis or a common abbreviation ("e.g.", "vs."). Leading `>` and `[!kind]` markers are no longer part of the headline.
- **KB Health sets aside more personal paperwork** (UI audit card R5; `Scout/KnowledgeBase/Models/KBGraph.swift`, `KnowledgeBaseService.swift`, `Views/KBStatsView.swift`). Certificates, estimates, warranties and payslips under a `personal` folder now join receipts and invoices on the "Not counted" line, now worded "N paperwork notes". Outside `personal/` those words stay live ("tls-certificate-rotation"). Reports are never set aside. Same rule as `/scout-status`.

### Removed
- **The Grape graph package** and the SwiftUI graph views built on it (`KBMapView`, `KBLocalGraphView`), and the SwiftUI block reader (`KBEditableView`); the web map and reader replace them.

## [0.18.16] - 2026-11-17

### Added
- **A Health page that reads the run ledger** (UI audit card C8; `Scout/Health/*`, `Shell/MainWindowView.swift`, `Shell/SidebarView.swift`, `Shell/AppState.swift`). A new sidebar row, Health, gets a warning dot when run health is red. The page reads `scoutctl runs --json` at launch, whenever `.scout-logs/run-outcomes.jsonl` changes, and every 5 minutes.
  - **Findings.** Every run-health finding is grouped as "Needs fixing" or "Worth a look". Each shows the run's own error line, "How to fix" and Show log. Notes and the doctor's informational lines go under a collapsed "Everything else".
  - **Recent runs.** The last two weeks of runs, in plain words: "Skipped: privacy checks not confirmed", "Stopped: took too long", "Paused: usage limit" (with when it resets). Each run shows its length (awake time), agent and model. A line is added when a run went without write protection or Scout had to put a protected file back. "Needs attention" hides routine runs and skips.
  - **Older engines.** An engine without `scoutctl runs` gets an "update the engine" notice instead of an error.
  - Statuses and failures use the plain-language pass's `DisplayName` and `Problem` (C4); findings show through `ProblemView`, with Show log as its action. `Health/RunOutcomeDisplay.swift` keeps only the write-protection, integrity-check and severity wording.
- **Run health reaches Control Center and Schedules** (UI audit card C8, the two parts #661 left out; `Scout/ControlCenter/RunHealthBanner.swift`, `Scout/ControlCenter/ControlCenterView.swift`, `Scout/Schedules/SlotWarningLines.swift`, `Scout/Schedules/SlotTableRow.swift`, `SlotCard.swift`, `SchedulesMasterTable.swift`, `SchedulesMasterCards.swift`, `SchedulesView.swift`, `Scout/Health/RunOutcomeDisplay.swift`).
  - **A banner when run health is red.** Control Center shows the worst finding at the top, under the connector banner, through `ProblemView`: what went wrong, what to do, how many more problems the Health page has, and an "Open Health" button. It hides when run health is yellow or green. A stalled scheduler and a schedule that hasn't run are worded plainly ("Scout's scheduler hasn't run for 3 hours", "Morning briefing: Hasn't run for 3 days"), with the engine's sentence and command under Details. Those two findings wait 20 minutes before they reach the banner, as the engine's notifier does: right after the Mac wakes, the first read can see a scheduler that only looks stalled. The Health page and its sidebar dot show them at once.
  - **Warnings on each schedule.** A run-health finding about one schedule (`slot.stale`, `slot.never_fired`, `slot.fired_silent`) shows as a warning line under that schedule's row in the table view or at the foot of its card in the cards view: "Hasn't run for 3 days", "Hasn't run yet", "Ran 5 hours ago, but Scout has no record of how the run ended". A kind this app doesn't know shows the engine's sentence with the schedule's name. Notes stay on the Health page. The timeline view shows no warnings.
- **A Help menu** (app audit C11; `Scout/Help/HelpCommands.swift`, `Scout/ScoutApp.swift`). Help ▸ Scout Help no longer shows the system's "Help isn't available". The menu has Scout Help (the website), Scout on GitHub, Privacy Policy, Run Doctor…, Show Logs Folder (`<vault>/.scout-logs`), Export Diagnostics…, and a Troubleshooting group: the troubleshooting guide, Engine Settings… and Report an Issue…. Settings ▸ Engine has a Troubleshooting row with the same three tools under the same names.
- **Run Doctor… shows the results in the app** (`Scout/Help/DoctorView.swift`). It runs `scoutctl bootstrap doctor` and lists every problem, warning and run-health finding with its fix, not only the first one, or says plainly that the engine isn't installed, needs repair, or that the doctor couldn't run.
- **Export Diagnostics…: one text file to attach to a bug report** (`Scout/Help/DiagnosticsBundle.swift`, `DiagnosticsExportView.swift`, `DiagnosticsScrubber.swift`). It holds the app and engine versions, `scoutctl diagnostics` (doctor, run health, sandbox and runtime status, recent run outcomes), the app's view of recent runs, and the app's own log from this launch. The window lists what's included and shows the whole text, with a reminder to read it through before attaching it to a public issue, since a scrub can't recognise everything; Save… writes exactly that text and nothing is sent anywhere. It never holds note text, note or folder names, vault paths outside Scout's own folders, secrets, tokens, transcripts or run logs. The engine's report is redacted, and the app scrubs it again value by value with the same rules (the vault's note and folder names, dot-folders other than Scout's own included; the owner from block or flow YAML; delegate ids; custom connector names; the login name; people's and non-ASCII names anywhere; paths with spaces, on external volumes and in temporary folders; unknown JSON keys; credential shapes; emails; other sites' URLs and every URL's query). Log messages from categories that can quote notes (KB privacy labels) are withheld, and the engine install log keeps only each step's time, name and status. With an engine that has no `scoutctl diagnostics`, the section holds only the doctor's severity and finding ids. The collector runs off the main thread. A test builds a synthetic vault full of canary strings and checks none reaches the bundle.
- **Undo for the app's changes to your vault** (`Scout/Services/VaultWrite.swift`, `Scout/Services/VaultUndo.swift`, `Scout/Shell/WriteFeedbackOverlay.swift`, and each writer). Edit ▸ Undo (⌘Z) and Redo (⇧⌘Z) now reverse: marking an action item done or reopening it, snoozing it, adding, editing or deleting a comment, dismissing a Topics entry or renaming a topic, approving or declining a proposal, changing a wishlist or research item's status or priority, saving, deleting or renaming a knowledge-base note, and adding, editing or deleting a schedule slot. After each one an "Undo" toast shows for a few seconds. Done and Reopen undo each other through the engine by the task's `[#TAG]`, so they still work after a scheduled run edited the day. Everything else is undone by rebuilding the file's earlier bytes from the changed part the app recorded, and only while the file still hashes to what the app wrote: if a run changed it since, Scout refuses and says why instead of overwriting the run's change. A write gets no undo when a run wrote the same file at the very moment, when the file couldn't be read around it, or for a multi-line comment, and the app says which. Undoing a knowledge-base delete brings the note back; undoing a rename moves the note, its unsaved draft and the selection back. The window keeps one undo history, newest first, as Finder does; the Rich note editor keeps its typing history to itself, so ⌘Z while typing a note stops at the note's text. Undo lasts while the app runs (the last 100 actions); it isn't kept across restarts. Creating a note or a wishlist item can't be undone from the app.
- **The Sessions page's data source is injectable** (`Scout/Sessions/SessionIndexSource.swift`, `Scout/Sessions/SessionIndexService.swift`, `Scout/Shell/AppState.swift`). It asked `scoutctl session index`, which reads the Mac's real `~/.claude`, even when the app pointed at a test vault. A `FileSessionIndexSource` reads a fixed `sessions-index.json` instead and runs no process. Tests use it, and a Debug build reads one when its `sessionsIndexFile` default is set (`defaults write <dev bundle id> sessionsIndexFile <path>`), which also stops the Sessions page watching `~/.claude`; a missing file shows as "fixture file not found". This covers the Sessions page only: Action Items' Launch Claude still looks up session folders in `~/.claude/projects`. Release builds ignore the default and are unchanged.
- **A big-vault fixture and layout tests** (`ScoutTests/Support/BigVault.swift`, `ScoutTests/Support/LayoutHarness.swift`, `ScoutTests/Shell/PageLayoutTests.swift`). `BigVault` writes an anonymised vault at the scale of a long-used one: hundreds of action items with paragraph-length titles, hundreds of KB notes with long names, 150 sessions across 14 projects, dozens of wishlist, research and proposal files, up to 12 days of runs and 36 connectors with long names. The tests check that every page, the Action Items filter row and the Sessions header lay out within the width they get at the minimum window, and render every page at 1100, 1280 and 1600 pt at the minimum height. With `TEST_RUNNER_SCOUT_LAYOUT_SNAPSHOTS=<dir>` they also write a PNG of the whole window per page, size and appearance (light and dark) for review.
- **Help ▸ Scout Glossary**: a searchable window defining the words Scout can't avoid (Scout folder, knowledge base, schedule, run, session, engine, briefing, consolidation, dreaming, research, proposal, agent copy), with the other names each goes by (vault, slot, delegate, scoutctl). Page titles show the definition as a tooltip.
- **A Run protection card in Settings ▸ Engine** (app UI audit card C9; `Scout/Shell/RunProtectionSection.swift`, `Scout/Engine/RunProtection{,Model,Service}.swift`). In plain words it shows whether scheduled runs get write protection (and why not), whether Scout's privacy checks load in the installed Claude Code and when that was last checked, what the last run's file check found (clean, or files Scout had to put back), whether the commit and message broker started, and which agent, model and time limit each scheduled slot runs with. Every problem comes with its fix and, where there is one, a button: Turn on, Check again (the privacy check is free: it talks to a local stand-in, never a model) or Show log. The owner's switch for write protection is here: "Turn off…" asks first and explains the risk, and nothing else in the app can reach it (the engine also refuses `sandbox off` from a scheduled run). The card reads `scoutctl protection status --json`, which only reads, whenever Settings ▸ Engine appears; whether write protection works comes from the last scheduled run ("On, not tested yet" before there is one), and only Check now, Check again or Turn on tests it there and then (`--check-sandbox`). An engine without the command says to update. The test fixture is a byte copy of the engine's generated contract fixture.
- **A Go menu with ⌘1–⌘9, and a native sidebar** (`Scout/Shell/GoCommands.swift`, `Scout/Shell/SidebarView.swift`, `Scout/Shell/MainWindowView.swift`, `Scout/ScoutApp.swift`). Go ▸ Control Center through Go ▸ Settings jump to each page with ⌘1 to ⌘9, in sidebar order, and reopen the main window if it was closed. Health is in the menu without a shortcut, since the nine digits are taken. The sidebar is now a system sidebar list: the arrow keys move between pages, VoiceOver reads each row with its badge ("Proposals, 2 awaiting a decision"), and the Settings and Health attention marks are symbols with a spoken label, not colour-only dots. Badges use the system's sidebar badges.
- **Settings ▸ General ▸ Text size** (`Scout/Utilities/TextScale.swift`, `Scout/Utilities/DesignSystem.swift`, `Scout/Shell/SettingsView.swift`). Standard, Large, Larger or Largest. macOS gives apps no system text size to follow, so every font the app draws now goes through this one setting, and changes apply to every window at once. The design system also gains a semantic type scale (`DS.font(.caption)`, `.label`, `.body`, `.headline`, `.title`, `.display`) for new views. Fixed `.system(size:)` and text-style fonts across the app now go through the design system, so they scale too, and the KB editor's text follows on its next restyle. A test fails if a raw `.system(size:)` or text-style font is added outside the design system.

### Changed
- **The Control Center takes run statuses from the run ledger.** A run the ledger records shows the ledger's outcome, matched by its log file name. Safety skips (privacy checks, write protection, agent runtime, writer lease) and redundant skips now show as skips instead of "running" and then "orphaned". These are C3's skip statuses; the ledger maps onto them directly, and C3's log-line matching stays the fallback. Runs with no ledger row keep their log-derived status: older engines, or a run still going.
- **`DoctorReport` decodes the doctor's `notes`.**
- **One model for the app's vault writes** (`Scout/Services/VaultWrite.swift`, `Scout/Services/WriteProblem.swift`). Whole-file writes (a note's save or creation, the schedule) are refused when the file's bytes differ from what the page loaded. Targeted writes (a tagged action item, a Topics entry, one frontmatter field of a proposal or wishlist item) are applied to the file as it is now rather than checked, since they can't overwrite anything else in it; an action item with no `[#TAG]` is found by its text, so it's refused when the day file changed since it was shown. Note saves compare bytes, not text, so two Unicode spellings of the same character no longer pass for the same file; a note that starts with a UTF-8 byte-order mark still saves, and keeps it. The schedule's check compares bytes as well as the file time, and runs again just before the rename, so an edit made while `schedule validate` runs is no longer overwritten; two schedule saves in a row each build on the one before, so neither drops the other. Note saves and every undo or redo keep the file's permissions and write through a symlink instead of replacing it. Write failures read the same on every page: what happened, what to do, details to copy. Pages reload from disk after every write, whether it worked or not. The field writers take the file time before reading, so a write landing between the two no longer slips past their check. (The run feedback note and app-private state keep their own handling.)
- **Plain language across the app** (`Scout/Utilities/PlainLanguage/`, card C4 of the 2026-11-16 UI audit). Engine names no longer reach the owner. One module, `DisplayName`, turns run types, run statuses, run-ledger outcomes, failure classes, schedule keys and kinds, catch-up policies, connector keys and health levels into words: `rateLimited` reads "Paused: usage limit", `skipped_gates` "Skipped: privacy checks not confirmed", `dreaming-nightly` "Nightly dreaming", `mcp:claude_ai_Slack` "Slack". A value it doesn't know reads as words ("Skipped disk full"), never as the raw key. Run rows, run detail, the menu-bar panel, the Now strip, Control Center signals, the run search and type filter, the connector alert banner and popover, and every Schedules view (table, cards, timeline, filter chips, pills, detail header) use it. Run search now matches what the row shows ("morning briefing", "usage limit", a date).
- **The same thing has the same name on every page.** "Fire now" and "Retry" are "Run now" and "Run again"; "Retry (bypass budget)" is "Run anyway (ignore budget)". The schedule form says Name, If the Mac was asleep (Run late / Skip / Latest only, explained the way the engine applies them: since #193 Skip still runs late inside the catch-up window), Wait between runs, Script, Catch-up window and Kind of work, with a line of help under each, and its alerts no longer mention schedule.yaml or "single-fire-per-tick priority". Proposals, the Schedules empty state, the upcoming-runs strip, Settings and the onboarding welcome drop `scoutctl`, `SKILL.md`, launchd and folder names; the install details sit behind "What gets installed?". A connector alert says how to fix that connector (reconnect in claude.ai, sign in with `gh`, turn on the Chrome extension, restart the WhatsApp bridge, check the Telegram token), with the roster's command-level advice behind Details; connector names follow `connectors.yaml`.
- **One way to show a problem** (`Problem`, `ProblemView`). It says what happened, why it matters and what to do, offers buttons (Try again, Open Settings), and keeps the engine's own words behind Details and Copy details. The Sessions banners, the Action Items engine banner, the upcoming-runs error and the header of a failed or skipped run use it; health findings (`Problem(finding:)`) and write errors are ready to.
- **The Schedules page says "schedule", not "slot", in the last places it didn't** (`Scout/Schedules/`, `Scout/Services/ScheduleEditService.swift`, `Scout/Shell/WriteFeedbackOverlay.swift`): the detail pane's close button ("Close schedule details"), Edit ▸ Undo/Redo ("Undo Add Schedule", "Edit Schedule", "Delete Schedule") and the undo toast ("Schedule added"/"saved"/"deleted"), the empty detail pane ("Pick a schedule to edit"), the model tag's tooltip, and the new schedule's name errors ("Enter a name"; "Use lowercase letters, digits and dashes…").
- **Text colours meet WCAG AA** (`Scout/Utilities/DSPalette.swift`, `Scout/Utilities/DesignSystem.swift`). The faint inks `Ink.p3` and `Ink.p4` were about 3.7:1 and 2.3:1 on light paper; they, the accent ink and the ok, warning and error colours now reach 4.5:1 on every paper surface, the backdrop tint included, in light and dark mode. Labels on the accent fill (Save and New buttons) and on slot-type pills use a dark ink, since white there was 1.6–3:1. With Increase Contrast on, the faint inks and hairlines get stronger. The warning colour is now orange in light mode, so it no longer looks like the amber accent, and the accent wash is darker in dark mode so text on it stays readable. The connector alert banner uses the palette's error red with dark text instead of white, and the weekday circles on schedule rows use dark letters. Strikethroughs, outlines and timeline ticks keep their light weight through a separate decorative colour. All colours live in one palette, and a test checks every text-on-surface pair the app uses.
- **Reduce Motion is honoured everywhere** (`Scout/Utilities/Motion.swift`, and the views that animate). Card, section, detail-panel and settings-toggle animations apply instantly when Reduce Motion is on, and the Knowledge Base link graph appears already laid out instead of drifting into place.

### Fixed
- **Item bodies render headings, task lists and every aliased wikilink** (app UI audit card C12; `Scout/PerFileItems/Models/MarkdownBodyBlock.swift`, `Scout/PerFileItems/Views/MarkdownBodyView.swift`, `Scout/ActionItems/Views/InlineMarkdownText.swift`). Wishlist and Research cards, and an action item's context note, showed `## Status` and `- [x] …` as literal text. They now render as headings and as read-only checkbox lists, nested by indent (2 spaces, 4 spaces or tabs). A checkbox with no text stays plain text. An aliased wikilink written with an escaped pipe, `[[note\|alias]]` (the form notes use in table cells), kept the backslash on its target and opened nothing; it now opens the note. A wikilink inside a code span stays literal code instead of turning into link markup.
- **The usage card counts Scout's own runs, once each** (`Scout/ControlCenter/UsageRailCard.swift`, `Scout/Services/ScoutUsageService.swift`, `Scout/Models/ScoutUsage.swift`, `Scout/Shell/StatusBarView.swift`, `Scout/Shell/AppState.swift`). On a real vault the card showed about 270,000M tokens "today", rising by about 2,000M a minute, with $0 cost. It summed the vault's per-session token log on its own. It now shows the engine's figures (`scoutctl budget usage --json`): finished scheduled runs only, never your own Claude sessions, each message counted once. Input and output are shown apart from cache reads and writes, in K/M/B/T units, and the day and week follow the vault's timezone instead of New York's. The cost line says how the figure was found (Claude Code's figure, estimated, at least $X when some runs reported no cost, or unknown), so an unmeasured $0 no longer reads as a measurement. The status bar's cost cell ("runs today") uses the same figure. The "Quota: TBD (Phase 2)" placeholder is gone. It re-reads the figures when the usage tracker changes and when the vault's day ends, so "today" doesn't carry yesterday's figures past midnight. It needs an engine with this release; with an older one the card says it needs a newer Scout engine.
- **The run-log parse cache is one file per build and vault** (`Scout/Services/SessionLogParseCache.swift`). It was one fixed `~/Library/Caches/Scout/session-parse-cache.json` for every build and vault, so a dev build or a second vault rewrote the installed app's cache and each re-parsed every log at launch. It now lives at `~/Library/Caches/Scout/parse-cache/<bundle id>/<vault key>.json`, the vault key a hash of the vault's path. The shipping app (`com.scout.Scout`) deletes the old shared file once at launch; a dev build never does, so it can't remove the file an installed app still reads.
- **A failed schedule load can no longer lead to an overwrite** (`Scout/Services/ScheduleEditService.swift`, `Scout/Services/StaleScheduleError.swift`, `Scout/Schedules/SchedulesView.swift`, `Scout/Schedules/SchedulesHeader.swift`). When `scoutctl schedule list` failed, the Schedules page showed the empty state with "+ Add slot", and saving from there wrote a `schedule.yaml` holding only the new slot, because the stale-file check was skipped whenever no file time had been recorded. A failed load now shows "Couldn't load the schedule" with Retry, the New button is off until a load succeeds, and the app refuses to save or delete unless the last load succeeded. The stale check always runs: a file that appeared, vanished or changed time in either direction since the load is stale, and the file time is taken before `scoutctl` reads the file. A schedule file that exists but can't be read stops the save instead of being rewritten without its header.
- **Unsaved knowledge-base edits survive navigation** (`Scout/KnowledgeBase/KBDraftStore.swift`, `Scout/KnowledgeBase/Views/KBEditorView.swift`, `Scout/KnowledgeBase/KnowledgeBaseService.swift`, `Scout/AppDelegate.swift`). Opening another note, a wikilink, a backlink, a search hit, the overview or another page used to drop the draft. The app now keeps each note's unsaved draft while it runs and restores it when you come back, with the "unsaved" marker, and still warns if the file changed on disk in the meantime. Renaming a note carries its draft along, including when the file moved but the git commit failed (that error now shows; it used to vanish with the editor). Quitting with unsaved drafts asks first and names the notes.
- **Esc on "File changed on disk" keeps your edits** (`Scout/KnowledgeBase/Views/KBEditorView.swift`). "Reload" had the cancel role, so Esc discarded the edits. The alert now offers Overwrite, Keep my edits (the cancel action) and Discard my edits and reload.
- **The KB editor never shows an unreadable file as an empty note** (`Scout/KnowledgeBase/Views/KBEditorView.swift`). A file that exists but can't be read (not UTF-8, or unavailable) shows "Couldn't read" with Retry instead of a blank editor whose text Overwrite could have written over the file.
- **Read mode's inline edits are part of the note's draft as you type** (`Scout/KnowledgeBase/Views/KBEditableView.swift`). Edits to a block or a table cell used to sit in the inline editor until you clicked its confirm button, so navigating away, quitting or pressing Esc lost them. Each keystroke now goes into the draft, so the note shows "unsaved", the edit survives navigation and the quit prompt counts it. Esc closes the editor and keeps the change; a Discard button puts the block back. While an inline edit is open, "Send to Scout" waits, since it saves the note at once. The confirm button now says Done, not Save: it only closes the editor, and Save (⌘S) writes the file.
- **A failed comment keeps its text** (`Scout/ActionItems/Views/CommentComposerView.swift`, `Scout/ActionItems/Views/CommentListView.swift`, `Scout/ActionItems/Views/TaskCardView.swift`). Adding or editing a comment cleared the text before the write, so a failed write lost it. The text now stays in the open editor until the write lands.
- **Quick-action errors show on collapsed cards** (`Scout/ActionItems/Views/TaskCardView.swift`). A failed Done, Snooze or Reopen from a collapsed card's header now shows its error under the header instead of only inside the expanded card.
- **The run Feedback tab never saves over a note it couldn't read** (`Scout/ControlCenter/Detail/FeedbackTab.swift`). An unreadable note loaded as empty text, and the next save deleted it. It now shows "Couldn't read the saved note" and turns editing off. Opening a note or switching runs no longer rewrites it, and an edit typed just before switching runs is saved to its own run's note.
- **An unreadable connector-acknowledgement file is set aside, not replaced** (`Scout/Services/ConnectorAckStore.swift`). A torn `.scout-cache/connector-alerts-acked.json` loaded as no acknowledgements, and the next acknowledgement overwrote the file. The app now moves it to `connector-alerts-acked.json.unreadable` before writing, and reads dates with fractional seconds too.
- **Pages fit the window at 1100, 1280 and 1600 pt** (UI audit card C6). The Action Items filter row no longer runs off the left edge: when the nine section chips don't fit beside the status control, they fold into a "Sections" menu, and at the narrowest the status control folds into a "Show" menu too; each menu's label says what is chosen (`Scout/ActionItems/Views/FilterChipsView.swift`, `Scout/ActionItems/ActionItemsView.swift`). The Sessions title never wraps or disappears: when the controls don't fit beside it they move to a second row, a long project name is shortened in the middle, and below a 1000 pt page the 380 pt detail pane steps aside until a session is selected, then opens at 340 pt with a close button (Esc closes it too) (`Scout/Sessions/Views/SessionsHeader.swift`, `Scout/Sessions/Views/SessionsView.swift`, `Scout/Utilities/DetailPaneLayout.swift`). Schedules does the same, so the weekday column and type chips show at 1100 pt; the close button and Esc never close it over a new slot or unsaved edits, and at full width Esc leaves either pane open (`Scout/Schedules/SchedulesView.swift`). At the minimum window Control Center puts its rail under the main column, so the Now / Today / Next values are no longer cut to a few letters (`Scout/ControlCenter/ControlCenterView.swift`). Board lanes show their scroll bars and cut long project names in the middle (`Scout/Sessions/Views/SessionsBoardView.swift`). The run detail's seven tabs and the slot form's Type and Model choices become a menu when the panel is too narrow for the segments (`Scout/Utilities/AdaptiveSegmentedControl.swift`, `Scout/ControlCenter/RunDetailView.swift`, `Scout/Schedules/SlotEditForm.swift`). The Knowledge Base's Links/Graph panel narrows so the editor keeps at least 380 pt (`Scout/KnowledgeBase/Views/KnowledgeBaseView.swift`). Long values stay readable: a KB health or top-hub chip with a long note name is cut in the middle with the full name in its tooltip instead of running off the page, because a chip wider than its line now gets the line's width (`Scout/Utilities/FlowLayout.swift`, `Scout/KnowledgeBase/Views/KBStatsView.swift`); a long Wishlist or Research body is clipped behind "Show more", a Topics step title is cut at the end with the full title in its tooltip instead of scrolling sideways, and a long connector name stays on one line in the health card (`Scout/PerFileItems/Views/PerFileItemCardView.swift`, `Scout/ActionItems/TopicBoard/StepRowView.swift`, `Scout/ControlCenter/ConnectorHealthRailCard.swift`).
- **Saving a schedule slot keeps its agent runtime** (`Scout/Models/Slot.swift`, `Scout/Schedules/SlotDraft.swift`, `Scout/Services/ScheduleEditService.swift`). The app rewrote `schedule.yaml` without the `agent_runtime:` a slot may name, so any save in Schedules silently reset every slot to the default agent. The slot now carries it from `scoutctl schedule list --json` through the editor and writes it back unchanged; a slot without one stays without one. The slot form shows it read-only as "Runs on Claude Code" (or "Runs on Scout's default agent"); choosing an agent comes later. It needs an engine with this release: an older engine doesn't report the field, so a save there still drops it.
- **Scout's status is now the engine's real state** (card C3; `Scout/Shell/ScoutStatus.swift`, `Scout/Shell/AppState.swift`, `Scout/Shell/MenuBarIcon.swift`, `Scout/Shell/MenuBarExtraContent.swift`, `Scout/Shell/StatusBarView.swift`). The menu-bar icon, the menu-bar panel and the window's status bar now share one status, so they can no longer disagree. Before, they read only the last run, so with no engine, a broken engine or an engine whose health check couldn't be read they still showed "Ready", "Scout daemon · healthy" and the plain bolt. They now say "Scout isn't set up", "Finish setting up Scout", "Scout's engine is broken", "Can't read Scout's engine", "Scout needs attention", "Scheduled runs need attention" or "Runs paused", with a button to fix it ("Set up Scout…" or "Open Settings"). Until the first health check answers they say "Checking Scout…". Engine warnings keep "Ready" but in amber rather than green. Failed runs are described in words ("Morning briefing ran out of time"), not raw status names. The menu-bar icon has a VoiceOver label for each status.
- **Settings ▸ Engine lists every doctor finding, grouped by severity** (`Scout/Engine/EngineSettingsModel.swift`, `Scout/Shell/EngineSettingsSection.swift`). Before, it showed only the first run-health finding. Now it shows every install error and warning and every run-health finding under Problems, Warnings and Notes, each with its fix, the failing run's own line and "Show log". A severity this app doesn't know is listed under Warnings rather than hidden. The Health row gives the counts ("2 problems · 1 warning"), and "Healthy, with warnings" is amber, not green.
- **Runs the runner skipped no longer show as running, then orphaned** (`Scout/Services/RunSkipLine.swift`, `Scout/Models/Run.swift`, `Scout/Services/SessionLogService.swift`). The runner's skip lines are now recognised: privacy checks that didn't load (`skipped_gates`), a write sandbox that couldn't be set up (`skipped_sandbox`), an agent runtime that refused or couldn't resolve a model (`skipped_runtime`), the daily token ceiling (`skipped_budget`), the repository lease (`skipped_lease`) and a redundant run after a lock wait (`skipped_redundant`). Each has its own run status, named after the run-ledger outcome, and its own reason in the panel and in the run row's icon. This is an interim step until the app reads the run ledger. A run that waited for the session lock and then ran is no longer marked as skipped.
- **Placeholder values are gone** (`Scout/ControlCenter/NowStripView.swift`, `Scout/ControlCenter/ControlCenterView.swift`, `Scout/Schedules/SlotEditForm.swift`). The Today column shows the vault's own daily budget (from `scoutctl budget show`), or none, instead of "budget $8.00". Repo state shows the vault's real branch from `.git/HEAD`, or no branch row without a repository, instead of "branch main", and the "obsidian mirrored" row is gone. The disabled "Remote (Plan 7)" runtime picker is removed.
- **The Keyboard card lists only real shortcuts** (`Scout/ControlCenter/ControlCenterView.swift`): ⌘. (close run details), ⇧⌘F (expand run details) and ⌘, (Settings). ⌘1, ⌘2, ⌘R, ⌘K and ⌘↵ were listed but never bound.
- **The notification settings now work, and clicking a notification opens the run** (`Scout/Services/NotificationService.swift`, `Scout/AppDelegate.swift`, `Scout/Shell/SettingsView.swift`). "Notify on failed runs" and "Notify on rate-limit" were saved but never read. Failed, timed-out and unfinished runs, and runs skipped because Scout couldn't run them safely, now follow the first switch; usage limits follow the second. Routine skips (budget, lock, lease) no longer notify. A run that fails or is skipped before the app sees it running now notifies too; runs already on disk at launch don't. Notifications read "Research was skipped / Couldn't protect this run" instead of "Scout — research state changed", and clicking one opens that run in the Control Center.
- **Unsaved schedule edits survive switching schedules** (`Scout/Schedules/SlotDraftStore.swift`, `Scout/Schedules/SlotDraft.swift`, `Scout/Schedules/SlotEditForm.swift`, `Scout/Schedules/SchedulesView.swift`, `Scout/Services/ScheduleEditService.swift`, `Scout/AppDelegate.swift`). Picking another schedule, adding one or leaving the Schedules page used to drop the form's unsaved edits without asking. The app now keeps each schedule's unsaved edits while it runs and restores them when you reopen it, as the knowledge-base editor does with notes. A new schedule you added but haven't saved is still there when you come back to the page. If the schedule changed outside the app while your edits were put aside, the restored form takes the saved values for the fields you didn't touch and keeps yours for the ones you did. When one of your fields changed too, the form names it; Save keeps your value and Revert takes the saved one. The same applies when an undo or reload changes the open schedule, so an undone save now shows in the form instead of leaving the old values behind as unsaved edits. Edits to a schedule that was then removed (outside the app, or by undoing its add) can't be saved, so they are dropped and the Schedules page says which. When a save or delete reaches `schedule.yaml` but the page can't read it back afterwards, the app now says the change was saved and keeps its undo, instead of reporting a failed write that could be retried as a duplicate. Quitting with unsaved schedule edits asks first and names the schedules, as it does for notes.
- **VoiceOver can name and operate the custom controls** (`Scout/Shell/SettingsComponents.swift`, `Scout/Utilities/EditorialSegmentedControl.swift`, `Scout/ActionItems/Views/FilterChipsView.swift`, `Scout/ControlCenter/ActivityHeatmapView.swift`, `Scout/Schedules/*`, `Scout/KnowledgeBase/Views/*`, `Scout/PerFileItems/Views/AddItemSheet.swift`, and the views with icon-only buttons). Settings switches are announced by their row's title with an On/Off value, and settings fields by their label instead of the placeholder. Segmented controls, filter chips, KB map filters and schedule rows report which one is selected. Heatmap days are buttons that say the date and the runs. Weekday toggles say the day and whether it is on. Icon-only buttons (Reveal in Finder, Close, Expand, Edit and Delete comment, New note, Copy format and others) have names. The KB link graph offers VoiceOver a list of its notes, most-linked first, each of which opens the note. Schedule table rows are buttons, so they take keyboard focus. Buttons using the app's plain style draw a focus ring when focused from the keyboard. The Add item sheet focuses its title field.

### Changed
- **Knowledge Base health counts live notes only** (app UI audit card C12; `Scout/KnowledgeBase/Models/KBGraph.swift`, `Scout/KnowledgeBase/KnowledgeBaseService.swift`, `Scout/KnowledgeBase/Views/KBStatsView.swift`). On a mature vault, nearly all the dangling links came from one archived snapshot, and the orphans were receipts. Notes under a folder named exactly `archive` or `archived`, and receipts and invoices (a folder named exactly `receipt(s)` or `invoice(s)`, or that word in the file name or frontmatter `type:`; the rule `/scout-status` uses), are now left out of the health rows, the hubs, the degree figures, the clusters and the by-type counts, and listed on a `Not counted: N archived notes · M receipts` line. The note and connection totals still count every note.

## [0.18.15] - 2026-11-16

## [0.18.14] - 2026-11-16

### Fixed
- **Connector alerts reach the banner again** (`Scout/Models/ConnectorAlert.swift`, `Scout/Services/ConnectorHealthService.swift`). The app parsed `.scout-logs/connector-alerts.log` as the pipe-delimited lines of the retired bash report; the engine's Python report writes a different line, so every alert was dropped and the banner and its acknowledgements never showed anything. The app now reads the engine's `.scout-logs/connector-alerts.json`, which holds the current alerts with a `first_seen` per alert, so an acknowledgement lasts for that alert's streak (runs that don't call the connector don't end it) and an alert a later run clears leaves the banner. A missing, torn or unknown-schema state file no longer prunes acknowledgements. It needs an engine with this release; an older one writes no such file, and the banner stays empty as before. The test fixture is now a byte copy of the engine's generated contract fixture.
- **Control Center's session list reaches past its newest 30 runs** (`Scout/ControlCenter/RunWindow.swift`, `Scout/ControlCenter/SessionsListView.swift`). The list showed the first 30 runs that passed the filters and nothing else, so an older run could not be opened from the app. It now shows the same first 30, then "Show 30 more" and "Showing 30 of N" below them. Changing the search, the type filter or the day goes back to one page.

## [0.18.13] - 2026-11-15

## [0.18.12] - 2026-11-13

## [0.18.11] - 2026-11-09

## [0.18.10] - 2026-11-07

## [0.18.9] - 2026-11-05

## [0.18.8] - 2026-11-05

## [0.18.7] - 2026-11-04

### Added
- **A planned task shows its `/scout-plan` time on the card** (`Scout/ActionItems/Models/TaskPlan.swift`, `Scout/ActionItems/ActionItemsParser.swift`, `Scout/ActionItems/Models/ActionTask.swift`, `Scout/ActionItems/Views/TaskCardView.swift`, `Scout/Profile/DisplayProfile.swift`, `Scout/Shell/ActionItemsDisplaySection.swift`). The `- estimate:`, `- block:` and `- actual:` lines `/scout-plan` writes under a task are read into the task instead of showing as three comments. An open task gets a clock chip in its header: `10:00-10:45 · 45m`, with the weekday first when the block isn't today, `· took 1h` once the actual time is logged, or just `45m` for an estimate without a block. A done task reads `Done · 1h`. The tooltip spells out the date, estimate, raw estimate, kind and actual. The app reads exactly the lines the engine treats as markers, so a hand-written `- block: waiting on Priya` stays a comment. `scoutctl`'s `--index` still counts the markers, so editing or deleting a comment adds the markers above it back into the index it sends, and the right comment changes with any engine version. Settings → Action Items has a Planned time switch (`actionItems.fields.plan` in `scout-display.json`, on by default) that hides the chip and the actual time on done tasks. A snoozed task never shows the chip, also when Snooze date is off.

## [0.18.6] - 2026-10-31

## [0.18.5] - 2026-10-30

### Added
- **Text in Action Items cards can be selected and copied with ⌘C** (`Scout/ActionItems/Views/TaskBodyView.swift`, `Scout/ActionItems/Views/TaskDetailsView.swift`, `Scout/ActionItems/Views/CommentListView.swift`, `Scout/ActionItems/Views/TaskCardView.swift`, `Scout/ActionItems/Views/BoardCardView.swift`, `Scout/ActionItems/TopicBoard/StepDetailView.swift`). In an open List card, the body, the sub-bullets, the comments and nested sub-tasks are selectable, like a context note already was. So are a Board card's tag, subject and link labels, and a Topics step's detail. Before, the only way to take text out of a card was the Copy button, which copies the whole task. A card's title and its collapsed summary stay click targets that open and close the card, so they aren't selectable. Links in selectable text open as before.
- **Action Items display options, kept in `scout-display.json`** (#290, spec #320; `Scout/Profile/DisplayProfile.swift`, `Scout/Profile/DisplayProfileCodec.swift`, `Scout/Profile/DisplayProfileService.swift`, `Scout/Profile/ActionItemsDisplayMenu.swift`, `Scout/ActionItems/ActionItemsArrangement.swift`, `Scout/ActionItems/ActionItemsLayout.swift`, `Scout/Shell/ActionItemsDisplaySection.swift`). Action Items can open in List, Board or Topics, sort tasks A to Z instead of file order, show one list instead of sections, use compact cards, and show references, the snooze date and a comment count on collapsed cards. Change them in Settings ▸ Action Items, or from the View menu next to the view switch, which shows only what applies to the current mode. The options live in `scout-display.json` in the vault root: the app writes only the keys you changed, keeps keys it doesn't know, and never commits the file. Without the file Action Items looks as before. A hand edit applies while the app runs, and a file the app can't read keeps the last good options and isn't overwritten. Settings also has the Topics Done range, saved as `actionItems.topics.doneRange`. The Topics view doesn't read it yet.

### Fixed
- **A `## 🎯 Today's Focus` section shows as Today's Focus** (`Scout/ActionItems/ActionItemsParser.swift`). The engine's phases gave the heading as both 💡 and 🎯, and about half of daily files used 🎯, which the parser read as an ordinary section. 🎯 now maps to the focus section like 💡; the phases now write 💡 only.

## [0.18.4] - 2026-10-27

### Added
- **The Knowledge Base tree shows a lock on private notes** (Raven-Scout/Scout#453; `Scout/KnowledgeBase/KBPrivacyLabels.swift`, `Scout/KnowledgeBase/Views/KBTreeView.swift`, `Scout/KnowledgeBase/Views/KnowledgeBaseView.swift`, `Scout/Shell/AppState.swift`). A note labelled `private` (its `visibility:` line, or a path default such as `knowledge-base/personal/`) gets a small lock next to its name. The app doesn't read frontmatter for this: it asks the engine, `scoutctl kb classify --reader owner --json`, for the files in open folders, up to 200 files per call. Each label is cached by the file's modification date, size and inode, so after a reparse only changed files are asked about again. A changed `scout-config.yaml` (its `privacy:` overlay can relabel any file) drops the cache. When `scoutctl` fails, the tree shows no locks and the exit code is logged (stderr only as private log data). An engine without `kb classify` (exit 2 or "No such command") isn't asked again until the `scoutctl` executable changes.

## [0.18.3] - 2026-10-21

## [0.18.2] - 2026-10-20

### Added
- **Choose the Claude model each scheduled slot runs on** (`Scout/Schedules/SlotEditForm.swift`, `Scout/Models/ModelChoice.swift`, `Scout/Services/ModelSettingsService.swift`, `Scout/Shell/ModelSettingsSection.swift`, `Scout/Schedules/SlotModelTag.swift`, `Scout/Services/SessionLogService.swift`). The slot editor in Schedules has a Model row: Default (the model named), Opus, Sonnet or Haiku. A full model ID set by hand in `schedule.yaml` shows as its own option and is kept on save. Settings has a Model section that sets the default for every slot without its own, written through `scoutctl model set-default` (the app never edits `scout-config.yaml`). Slots with their own model show a small tag in the table and cards; the rest look as before. A run's detail Metadata tab lists the model it ran on, read from the run log. Both pickers hide on an engine without `scoutctl model`, which would ignore the setting. Nothing changes until you pick a model: every run stays on Opus.

### Changed
- **CI also runs ScoutTests on Xcode 27, without blocking merges** (#337; `.github/workflows/app-ci.yml`). A new `xcode-27` job uses GitHub's free `xcode-27` preview image. It isn't part of the required `app-ci` check, and releases still build on Xcode 26.x. Grape 1.1.0 doesn't compile against the macOS 27 SDK yet; the fix is upstream in li3zhen1/Grape#78. Until Grape tags a release with that fix, the job patches its own throwaway copy of Grape so it can still test Scout's code. Shipped builds don't include that patch.

### Fixed
- **An archived group under an Action Items section opens from its whole header row** (#463; `Scout/ActionItems/Views/SectionView.swift`). Only the small arrow opened it before: on macOS a `DisclosureGroup` label doesn't take clicks, so the summary text did nothing. The group now keeps its open state in the section view, the way Recently Completed has since Raven-Scout/scout-app-legacy#122, and the state survives the reparse after a write. A link inside an archived group's summary now opens the group instead of following the link. Thanks to @ottomansky.
- **Saving a slot in Schedules keeps every slot's `model:`** (`Scout/Models/Slot.swift`, `Scout/Schedules/SlotDraft.swift`, `Scout/Services/ScheduleEditService.swift`). The app rewrites the whole `schedule.yaml` on save from the fields it knows. Now that the engine reads a per-slot `model:`, the app decodes it from `scoutctl schedule list --json` and writes it back, so a model set by hand isn't dropped the next time any slot is saved.
- **Scout builds on Xcode 27 except for Grape** (#337; `Scout/Services/GitService.swift`, `Scout/Services/Updates/UpdateService.swift`). The first Xcode 27 run found two more protocols that test actors couldn't conform to, `GitServiceProtocol` and `PluginUpdateChecking`. Both are now `nonisolated`, the same fix #353 made for `ProcessRunner`. `GitService.commitPaths` is pinned to `@MainActor` so it keeps the isolation it had. `KBTagTests` now imports SwiftUI for the chip text attributes, because the member-import-visibility check rejects them without that import on the macOS 27 SDK.

## [0.18.1] - 2026-10-13

### Security
- **Links in action items open only web and mail addresses** (Raven-Scout/Scout#435; `Scout/ActionItems/LinkSchemePolicy.swift`, `Scout/ActionItems/Views/InlineMarkdownText.swift`, `Scout/ActionItems/Models/TaskDeepLink.swift`, `Scout/ActionItems/TopicBoard/SideEntry.swift`). Action-item text is written from Slack, mail, GitHub and Linear content, and a click on any markdown link went straight to `NSWorkspace`, so a `[…](file:///…)` link could launch an app and another app's URL scheme would open that app. Only `http`, `https` and `mailto` links now render as links; any other scheme, including entity-encoded `javascript:`, renders as plain text. The click handler refuses anything else too. Wikilinks and `#TAG` chips work as before. A wikilink target can no longer add parameters to the `obsidian://open` URL it falls back to (`&`, `=`, `+` and `#` are now percent-encoded).

## [0.18.0] - 2026-10-13

### Added
- **Settings ▸ Engine shows an "Updates" row for an engine that updates itself** (#360; `Scout/Engine/EngineSettingsModel.swift`, `Scout/Shell/EngineSettingsSection.swift`). Engines installed with `install.sh` or Claude Code can now install each stable release on their own (`scoutctl self-update run`). When the engine's doctor reports that it does (an `update.last` note in `run_health`), the row reads "Automatic", with the last check and its result. A failed or held update shows "Needs attention" and its reason. That row replaces the "Copy /scout-update" hand-off. Engines the app manages are unchanged.

## [0.17.4] - 2026-10-13

## [0.17.3] - 2026-10-12

## [0.17.2] - 2026-10-12

## [0.17.1] - 2026-10-12

### Changed
- **Topics: tasks without a topic stand alone** (#397). Each is its own row,
  ordered among the topics by priority with what it blocks nested under it,
  instead of one collapsed "Other" group holding every untopiced task. When
  no task names a topic yet, a line above the board says so.
- **Topics: Inbox and Loose ends show only when the daily file has them**
  (#398), so a vault whose runs don't write those sections has no empty
  columns.
- **Topics: an expanded step shows its sub-bullets and context note** (#399),
  as the List card does.

### Fixed
- **Topics: Done shows the last 7 days** (#389). The window was the calendar
  week from Monday, so on a Monday it held only today's work. A done item
  with no `- Completed:` date now takes its day from the `### YYYY-MM-DD`
  subhead it sits under in Recently Completed, before falling back to the
  first daily file it showed up ticked in.
- **Topics: step rows render markdown** (#390). A row's second line showed
  `**bold**`, backticks and `[[wikilinks]]` as raw text; it now renders them
  like the List view's cards.
- **Topics: no generic "Your action" chip** (#391). A Mine step shows the chip
  only when it has an `- Action:`; the hover bubble still opens the prompt box.
- **Inline `[[wikilinks]]` in Action Items open the Knowledge Base tab**
  (#392). #380 routed only the `- Refs:` entity chips there; a wikilink in a
  task's text still opened Obsidian. It now opens the note in the KB tab,
  which falls back to Obsidian when it can't resolve the target. Linear keys
  still open Linear.

## [0.17.0] - 2026-10-12

### Added
- **Topics view mode for Action Items** (#340). A third mode next to List and
  Board groups tasks by workstream (`- Topic:`, then the topic's root session),
  nests blocked steps under the step that blocks them, orders by Linear
  priority and cycle, and parks on-hold work in one group. The state legend
  filters the board. Sub-steps (`- Parent:`) nest under their parent. A Mine
  step shows its next action as a chip; the chip or the hover bubble opens an
  inline "What should Claude do?" box that sends the note to the item's own
  session (resume a local one from its own folder, open a cloud one, or
  start a new one). Done shows this week, today or yesterday. Open rows are remembered. Tab walks
  the rows; Space expands one and Return asks Claude. A topic shows the
  user's own name from `action-items/topic-names.md` when there is one.
  Task edits stay in List.
- **Inbox, Loose ends, topic rename and close-for-good on the topic board**
  (#340). The board lists the daily file's `📥 Inbox` and `🧹 Loose ends`. A
  pencil on the topic row saves your own name through
  `scoutctl action-items rename-topic`; a × closes an entry through
  `scoutctl action-items dismiss`. Names go to `action-items/topic-names.md`,
  which runs never write. Both are hidden while the installed engine doesn't
  advertise `topic_board_v1`, and show once it does, without a relaunch. A
  failed save shows scoutctl's reason.

### Changed
- When a section or board column has more rows than it shows, a
  "Showing 20 of 53 · Show 20 more" line now sits right under its header, not
  only at the bottom of the list. When 21–40 rows are hidden, both lines also
  offer **Show all**. The 20-row page size is unchanged (Raven-Scout/Scout#356).
- An action item's entity chip (`[[people/alex]]` in `- Refs:`) opens the
  note in the Knowledge Base tab instead of Obsidian. Obsidian is now only
  the fallback when the KB can't find the note. In List view, a cross-ref
  chip (`#TAG`) scrolls to that item and outlines it, showing more rows first
  if the item is past the ones shown. If the item isn't in the list (done,
  archived or filtered out), a note says so (Raven-Scout/Scout#295).

### Fixed
- Action Items search matches a task's `[#TAG]` (typed with or without the
  `#`). Before, searching a tag found nothing, so a task beyond a section's
  first 20 rows could only be found with **Show more** or by searching its
  title (Raven-Scout/Scout#356).
- The engine update sheet no longer re-opens on every launch when Claude Code
  can't be found. It shows once; later launches skip the automatic update until
  Claude Code is found, then run it. Settings ▸ Engine still offers **Update**
  (Raven-Scout/Scout#346).
- **Claude Desktop — new Cowork task** now opens with the Scout folder
  attached, the same way the Claude Code session does. Before, the task
  started with no access to the vault (Raven-Scout/Scout#292).
- Hover-revealed controls (Comment for Scout, comment edit/delete, Ask
  Claude, the topic rename pencil, ×) and the pointing-hand cursor show only
  in the key window. In a background window the first click only brings the
  window forward, so a revealed button looked clickable but did nothing
  (Raven-Scout/Scout#294).

## [0.16.0] - 2026-10-11

### Added
- In-app updates through Sparkle: **Scout → Check for Updates…**, a daily
  background check, and a **Settings ▸ Updates** pane. An update badge shows
  when a new version is available. Debug builds never check.
- For engines Scout.app doesn't manage, the app detects when the plugin is
  behind and hands off to `/scout-update`.

### Changed
- The app now lives at `apps/macos/` in the Scout monorepo (was
  `Raven-Scout/Scout` repo root). No behavior change.
- The app and the plugin share one version and ship as one release, cut with
  `scripts/release.sh` (Raven-Scout/Scout#317). The plugin shipped 0.15.0 on
  its own, and the app was never released as 0.15.0; v0.16.0 is the first
  release of both.

### Fixed
- A failed update check (typically offline) no longer hides an update that was
  already found: the badge, menu-bar dot and footer item stay.
- **Settings ▸ Updates ▸ Check now** is disabled while an update check can't
  start (a background check or permission prompt is running), instead of
  silently doing nothing.
- An action on a task that changed after the list loaded now says so ("Task
  may have been edited externally") and the list reparses. The writer expected
  exit codes 2 and 3 for no match and ambiguous, which the engine never sent.
  It now reads the engine's 22 and 23. An engine older than the app that
  rejects a flag (exit 2, "No such option") shows as an environment problem,
  not a missing task. The writer's backfill-and-retry on a no-match is removed:
  it read the prefix at the task's old line number, which after an outside
  write can hold a different task.

## Releases before the monorepo

Up to v0.14.0 the app was released from its own repository, now
[Raven-Scout/scout-app-legacy](https://github.com/Raven-Scout/scout-app-legacy/releases). Those releases are
re-tagged `app/vX.Y.Z` here.
