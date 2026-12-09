# App redesign: design notes

What the prototype (`design/app-redesign/prototype/index.html`) shows, what was decided, and what the engine
and the daily file contract support. This file is the brief for whoever implements the redesign.

- **How it was checked.** Each element was compared with the daily file contract
  (`plugin/phases/core/action-items.md`), the app's parser (`apps/macos/Scout/ActionItems/ActionItemsParser.swift`)
  and the engine (`plugin/engine/scout/action_items/`), first on `origin/de-scout-next` (fb6fd950, 2026-12-08),
  then point by point on `origin/main` as questions came up (2026-12-09).
- **Branch caveat.** `origin/main` is 87 commits ahead of that branch on the app side: it drops the Proposals,
  Wishlist and Research pages and adds Changes and Lab. The slice 1 plan
  (`docs/superpowers/plans/2026-12-09-daily-briefing-slice-1.md`) rests on a separate check of the Daily
  Briefing against `main`; section 7 lists what that check found.
- **Scope of the prototype.** Daily Briefing, the item page, Meetings and the meeting file page. Control
  Center, Health, Sessions, Schedules, Lab, Changes, Settings and the menu-bar popover are unchanged.
- **Rule for the first version.** Build only what the current engine and contract support. Everything else is
  listed under "Needs engine work" and waits for its ticket.

## 1. Decided for the app

App work only unless a line says otherwise.

### Shell and navigation

- The app opens on **Daily Briefing** (today's "Action Items").
- Sidebar: Daily Briefing, Meetings, Sessions, Lab, Knowledge Base; under "Scout itself": Control Center,
  Health, Schedules, Changes. Questions is not in the first version.
- An item, a meeting file, a note and the digest open as a **full page beside the sidebar** with a breadcrumb
  and Back, not as a sheet and not by jumping to another tab.

### Daily Briefing: header

- **A page header replaces the floating toolbar.** The current toolbar (day navigation, "Sections", Reveal in
  Finder, search) shares one strip with the window title and its parts overlap.
- The title is the page's name, as on every page, followed on the same line and at the same size by the day:
  "Daily Briefing | Tuesday, December 8". The line below has "Today", week, quarter and the last run.
- On the right: search (filters the list as you type), day navigation, and a "⋯" menu with "Select items to
  copy", "Reveal in Finder" and "Open in Knowledge Base". Select mode shows checkboxes and a bar with "Select
  all shown" and "Copy with full context", as today.
- "Sections: All" is replaced by the Open / Snoozed / Done / All switch and the space filter.
- **The header collapses on scroll** (kept for now, David, 2026-12-09; Daily Briefing only, short pages keep a
  fixed header). At the top of the list it is full height (119 px in the prototype). Once the list is scrolled
  it folds to one 52 px row with a smaller title and day, search, day navigation and the menu. The filter row
  folds away, and a chip names any filter that is not the default ("Work", "Snoozed", "Board"). Scrolling back
  to the top, or clicking the chip, brings the full header back. This is the macOS large-title pattern.
  Fallback if the shift proves distracting: the one-row header at all times, with the status line and filters
  as the first lines of the list.

### Daily Briefing: earlier days

- Previous and next day buttons, "Today" to return, and a calendar behind the day label. Days that have a file
  are bold in the calendar (new; the rest matches `DatePickerToolbarItem`). A day without a file gets the empty
  state the app has today.
- **An earlier day is read only** (David, 2026-12-09), with a line saying so and a link to today. Items are
  carried forward, so today's file is the place to change them. This changes the current app, which submits
  Done, Snooze and comments against the displayed day (`ActionItemsView`, `writer.submit(op, displayedDate:)`).
  The item page opened from an earlier day offers "Open on today".

### Daily Briefing: content

- **Main column:** Today's Focus, then Urgent, To Do and Watching, then "Recently completed" folded. Personal
  items sit in the main list with a tag.
- **Right rail,** scrolling on its own: "Meetings today" and "What Scout did".
- **Meetings today:** the rows of the daily file's Meetings table (time, name, Prep link, status). A row opens
  the meeting's file. A meeting with no matched series has no file and shows "No prep file".
- **What Scout did** is the Scout Digest, limited to what the contract defines: the summary sentence, the
  first three Files to Review rows under "Needs your attention", and a link to the full digest. The digest page
  has the summary, all Files to Review rows (each opens its note) and the KB Growth text.
- **"Also in today's file":** sections whose heading the contract does not define go into one expandable block
  at the end of the list, folded by default, with a count. Open, it shows each section's heading and lines as
  written, view only. Hidden when there are none. A section counts as unknown by its full heading, not only
  its emoji; today `ActionItemsParser.kindFor` goes by the emoji, which is how "Since the last run" (🎯) was
  drawn as a second Today's Focus.
- **Scrollbars:** the list and the rail show a scrollbar only while the pointer is over that pane. In the app
  this is the system's overlay scrollbar, so the views should not force scrollbars visible. A user who sets
  macOS to "Always show scroll bars" still sees both.

### Item page

- Summary, references, a **Sources** section under References, the context note, comments, and the action bar
  (Done, Snooze, Copy, launch an agent).
- Sources are the notes linked on the item line and in the context note. The engine's parser already collects
  every wikilink on the line and its sub-bullets (`context_links`). A source opens as a page with the item in
  the breadcrumb and an "Open in Knowledge Base" link. Today the app jumps to the Knowledge Base tab with no
  way back.
- Without engine work the page renders the context note's Markdown as it is, with proper type and spacing. The
  key-facts grid and the dated timeline in the prototype need engine work (section 3).

### Meetings

- A **Meetings page**: today's sessions, then each series with its dated sessions. A series row shows only what
  the registry has (name, space, calendar match) plus a count of the dated files in its folder.
- A **meeting page** is the meeting's dated file, `knowledge-base/<space>/meetings/<slug>/YYYY-MM-DD.md`
  (`plugin/phases/core/meeting-prep.md`), in three parts:
  - **Prep**, editable. Always rendered; a double-click on a section edits that whole section (the current
    editor on `main`, `KBEditorView`, edits one paragraph or list item). No Read / Rich / Source switch.
  - **Notes**, a plain text area saved to the file's `## Notes` section, which the synthesis step already reads.
  - **Synthesis**, read only.
- **Edits save continuously.** No Save button and no "unsaved" state, which differs from the current editor
  (Save, ⌘S, a conflict alert). Reload stays.
- No contract change is needed: Prep, Notes and Synthesis are already three sibling sections, and the app
  already edits knowledge-base files with `KnowledgeBaseFileWriter`, which refuses to overwrite a file that
  changed on disk and commits the edit.
- This covers the board ticket "Meetings section with prep view and note capture".

## 2. Supported as it is

No engine work needed for these.

- Today's Focus as up to 5 bullets with a bold lead; Urgent, To Do and Watching; Recently Completed.
- Done, Snooze, Add comment, Launch Claude Code and Copy on an item. Comments are `  - <author>: text`
  sub-bullets written by `scoutctl action-items comment`; the app can edit and delete them.
- Reopening a done item (`mark-done` has an `undo` mode; the app has a Reopen operation).
- Finding the context note by tag.
- Due labels: the engine reads `due <date>` from the item body (`past_due.parse_due`), so "Today" or
  "Fri 11 Dec" is the app formatting a real date. A due time such as "before standup" has no field.
- "Carried" items: a carried item has `_(carried in from YYYY-MM-DD)_` on its line, which the app already
  parses into a chip.
- Meeting prep files, the Meetings table and its Prep and Status columns. The file's path also gives the
  meeting's space.
- One daily file per day, which is all that browsing earlier days needs.

## 3. Needs engine work

Each entry says what the prototype shows, what exists, and what the first version does without it.

### A space on every action item

- **Prototype:** every item has a Work, Personal or HOA tag, and a filter narrows the page to one space.
- **Today:** an action item has no space. `ActionItem` (`action_items/parser.py`) carries priority, title,
  status, section, links, notes and fields. Spaces exist only as knowledge-base folders (`layout_spaces.py`,
  ADR 0011). The one hint in the daily file is the Personal section.
- **Options:** derive it (the engine resolves the item's context note or first linked note to a knowledge-base
  folder and reports that folder's space; items with neither fall back to the default space), or write it (runs
  add a space field to each item line or the context note's frontmatter). Deriving is the recommendation,
  because runs keep writing items as they do now.
- **First version:** open, see section 5.

### A context note with a fixed shape

- **Prototype:** a short summary, a grid of key facts, a dated timeline of what each run found, and older
  detail folded away.
- **Today:** a context note (`action-items/context/<TAG>.md`) is free Markdown with `tag`, `title`, `created`
  and `updated` in the frontmatter. The contract asks for a dated line only in two cases.
- **In the vault** (373 notes, counted 2026-12-08): 19 have dated lines at the top, 303 have an
  `## Earlier narrative` heading, 97 have `## Carried detail`, 27 follow the contract's shape. So most notes
  have no timeline, and none has a summary or key facts.
- **Needed:** a summary paragraph that runs keep current, key facts as frontmatter or a fixed block, and one
  dated entry per run in a form the app can split. Open: change the note format, or have the engine return a
  parsed view as JSON.
- **First version:** render the note's Markdown as it is.

### Questions

Not in the first version. The whole feature, app and engine, is the board ticket "Questions: Scout asks the
owner in the app, and the engine marks and collects the questions". The prototype keeps it behind
`SHOW_QUESTIONS` (off).

- **Today:** runs write a `### Your Input Needed` table in the digest (item, what Scout needs, priority). The
  rows have no id, the app's `DigestView` drops tables, and there is no way to answer.
- **The engine design already proposed** (David's review of Raven-Scout/Scout#179, 2026-08-10, taken up by the
  board ticket "Structured output"):
  - The session that writes a fact marks the gap inline: `[needs:<reason>: <the question>]`.
  - A closed list of reasons: `in-person`, `head-only`, `private-channel`, `pre-scout`, `ambiguous-record`.
  - A mechanical harvester collects the markers
    (`\[needs:(in-person|head-only|private-channel|pre-scout|ambiguous-record):\s*([^\]]{8,})\]`). No
    classifier and no priority field.
  - Resolution is deletion: the edit that writes the answer removes the marker.
  - The duty to mark sits in the shared KB-writing guidance. Each run counts live markers by reason.
  - A dismissed question goes on a stoplist, matched on topic and question.
  - Nothing emits or reads the marker today: `[needs:` appears nowhere in the plugin on either branch.
- **For the app:** there is no question record and no id; a question is a marker in a file. The app reads the
  harvester's output as `--json` with a contract fixture: file, reason, question, and the passage around the
  marker.
- **Still to settle:** where the app writes an answer so the next run finds it; what "Ask me tomorrow" and "Let
  Scout decide" map to; a reason for decisions (the closed list covers knowledge gaps only); the tie to
  Telegram. Connector failures are not questions and belong in Health.
- **Suggested answers** are a later addition; nothing carries answer options. Board ticket "Suggested answers
  on Scout's questions" (Nice to have).
- **Other places that already say "needs you"** on `main`: Sessions ("N need you"), Lab (a "Needs you" group,
  `LabListModel`) and Changes (`NeedsOKStrip`). Open: whether Questions shows only run questions, or one count
  across all four.

### Sections a run adds outside the contract

- **Direction (David, 2026-12-09):** drift may be wanted. A run may add a section outside the contract, but it
  should know it is doing so and justify it. **The reason is stated once, in Changes:** adding a section is a
  change to how Scout works, so it gets one entry on the Changes page, where it gets a verdict, can be undone,
  or can be proposed for the contract. The daily file does not carry the reason.
- **Sketch, not designed:**
  - The contract names its fixed sections as the standard set and says a run may add another only by recording
    that change.
  - The lint knows the standard set. A heading outside it with no recorded change fails the commit, with a
    message that tells the run to record the change or drop the section.
  - An added section must not reuse a standard section's emoji.
  - The app's "Also in today's file" block shows which run added a section and links to its entry in Changes.
- **Open:** how the changes map learns about it. Today it is built from commits to the brain files and scripts
  (`scout/changes/`); a section added to a daily file is not such a commit. Also the same rule for invented
  parts inside a standard section, which was not checked.
- **First version:** the block shows the sections as written, with no reason line.

### Smaller gaps

- **"New today" and "Changed today" badges.** No output carries them. `action_items/diff.py` compares two
  parses of a daily file and returns added, changed and removed items, but nothing exposes it per run. "New
  today" could be read from the missing carried marker, if runs write that marker reliably.
- **Workstreams.** An item's workstream is its `Topic:` line, with names in `action-items/topics.md` and
  `topic-names.md`. The vault's daily files from October to December have no `Topic:` line and neither names
  file exists, so the label and the Workstreams view stay empty until runs write the field. Cause not
  confirmed.
- **Today's Focus bullets carry no tag.** Opening the matching item from a bullet needs an optional `[#TAG]`
  on the bullet.
- **The digest is prose.** Counts as numbers and a split into corrected, updated and new lines would need the
  digest to mark each line. Fits the "Structured output" ticket.
- **Done or Snooze with a comment** is two writes today (comment, then done) and can half-fail. A `--comment`
  option on `mark-done` and `snooze` would make it one.
- **Unsnooze** has no engine command; the app undoes a snooze by restoring the file's previous bytes, which
  only works right after the snooze.
- **Done items that stay visible with a stamp.** The app decides this today. If the item should stay until the
  next run picks it up, the rule belongs in the contract so iOS behaves the same.

## 4. Left out on purpose

- **"Since the last run."** The section exists only in one vault. No code and no phase file writes or reads
  it, on either branch, and the vault's brain files do not define it. The heading first appears in a
  morning-briefing commit of 2026-10-15, and runs have copied it forward since. In the six daily files read
  (4 to 9 Dec) it held one entry per briefing or consolidation run, each covering the window since the previous
  successful run, carried across days. Runs are listed in Health, from the run ledger.
- **Applied rules** (Scout's edits to its own brain files, last 7 days). The Changes page on `main` already
  lists every such change from git, with the reason, a verdict and Undo. The daily file's table comes from a
  vault script (`scout/scripts/applied-rules.py`) and is not in the plugin or the contract.
- **"Your Input Needed"** goes with the Questions ticket.

## 5. Open

- **Space in the first version.** The space filter and the space tag on items need engine work. Either the
  first version ships without them, or it shows only what the daily file gives today (Personal, from the
  section).
- **Continuous save and commits.** A commit per keystroke is too many; on idle or on leaving the page.
- **Prep and runs.** A run that regenerates prep must not overwrite the owner's edits. The phase creates the
  dated file only when it does not exist yet, but nothing states that an existing Prep block is left alone.
- **"Next Session Notes (from inbox)"** under Prep should be renamed so it is not confused with the session's
  notes.
- **Stop writing "Applied rules" into the daily file?** Before removing the vault script's table, check what
  else reads it: the table's own note says a pre-flight check in the brain file (Step 0.6, `[APPLIED RULES]`)
  refers to it, and it is the only place the "back-port owed" column lives. A vault and brain-file change.
- **Not placed in the prototype yet:** Parked, Run notes and connector availability (probably Health), the
  backlog link, editing and deleting comments, the menu-bar popover.

## 6. Tickets on the Scout Next board

- "Launch prompt for an action item: pass references, not the full item and context note" (App).
- "Rich WYSIWYG editor for notes, in place of editing raw Markdown" (App, Low). Editing in the prototype
  follows the current app, raw Markdown per section.
- "Suggested answers on Scout's questions" (App + Plugin, Nice to have).
- "Questions: Scout asks the owner in the app, and the engine marks and collects the questions" (App + Plugin).
- Existing: "Meetings section with prep view and note capture", "Structured output".
- Not on the board yet: a space on action items, the context note shape, the rule for sections a run adds, and
  the smaller gaps in section 3.

## 7. What the check against `main` found (2026-12-09)

The prototype was compared with the app code on `origin/main`, element by element. What changes the picture:

- **The app opens on Control Center**, not on the action items (`MainWindowView.swift:12`). The sidebar is one
  group of eight pages, and a test pins their order and ⌘1 to ⌘8 (`AccessibilityFoundationTests`).
- **There is no page stack.** The window's selection is one enum, so "a full page beside the sidebar with a
  breadcrumb" is new work. It moved to slice 2.
- **An action item is a card that expands in place**, not a row that opens a page. The keyboard model, the
  inline comments, the context note and the plan chip all build on that. Slice 1 keeps the cards.
- **The page already has more than the prototype shows:** the environment banner, preamble cards, a View menu
  (sort, group, density, card fields), section hints, `<details>` archive groups, row windowing, the bulk copy
  bar with three formats, undo, and a launch menu with several targets. Slice 1 keeps all of it.
- **The default status filter is All**, the third view is called "Topics", and the Board is read only.
- **Meetings are drawn as a generic table** with no typed row and nothing to click. **The digest view draws
  bullets only** and drops its tables. An unknown section's bullets and tables are **not drawn at all** today.
- **Scrollbars are forced visible** on the list (`ActionItemsView.swift:317`).
- **Writes are allowed on any day**; the existing "writes enabled" environment value can carry the read-only
  rule.
- **The header's "updated by the 07:30 briefing"** has no source in the file. Slice 1 uses the file's
  modification time.
- **`CONTEXT.md` terms:** "action item" (not task or item), "daily action-items file", "workstream". The
  prototype and these notes say "item" and "daily file" in places; new app text follows the glossary.
