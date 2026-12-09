# Engine work the Daily Briefing redesign needs

Notes from checking the prototype (`design/app-redesign/prototype/index.html`) against the daily file contract
(`plugin/phases/core/action-items.md`), the app's parser (`apps/macos/Scout/ActionItems/ActionItemsParser.swift`)
and the engine (`plugin/engine/scout/action_items/`). Checked 2026-12-08 on `origin/de-scout-next` (fb6fd950).

**Branch caveat.** `origin/main` is 87 commits ahead of that branch on the app side: it drops the Proposals,
Wishlist and Research pages and adds Changes and Lab. The Action Items code differs in two files only
(`ActionItemsWriter.swift`, `TaskContextNoteSection.swift`), so the entries below still hold. The other
pages have to be reviewed again on a build from `main`.

Nothing here is filed as an issue yet.

## Needs engine work

### 1. A space on every action item

- **Prototype:** every item and meeting has a Work, Personal or HOA tag, and a filter narrows the page to one
  space.
- **Today:** an action item has no space. `ActionItem` (`action_items/parser.py`) carries priority, title,
  status, section, links, notes and fields. Spaces exist only as knowledge-base folders (`layout_spaces.py`,
  ADR 0011). The one hint in the daily file is the Personal section.
- **Options:**
  - Derive it. The engine resolves the item's context note or its first linked note to a knowledge-base
    folder and reports that folder's space. Runs keep writing items as they do now. Items with no note and no
    link fall back to the default space.
  - Write it. Runs add a space field to each item line or to the context note's frontmatter. Exact, but it
    changes the item format and every carried item needs it.
- **Open:** which option. Deriving is the recommendation, because runs keep writing items as they do now.
  Meetings need the same answer, probably from the calendar the meeting came from.

### 2. Questions that can be answered

**Not in the first version.** The whole feature, app and engine, is the Scout Next board ticket "Questions:
Scout asks the owner in the app, and the engine marks and collects the questions". The prototype keeps it behind
`SHOW_QUESTIONS` (off). Until then the digest's "Your Input Needed" table is the only place questions appear,
and the app still drops that table.

- **Prototype:** a "Scout is asking" block on the Daily Briefing, a Questions page, quick answers, a free-text
  answer, "Ask me tomorrow", "Let Scout decide", and an "Answered, waiting for the next run" list.
- **Today:** runs write a `### Your Input Needed` table in the digest (item, what Scout needs, priority). The
  rows have no id, the app's `DigestView` drops tables, and there is no way to answer. Today's Focus bullets
  also carry questions in prose. The Telegram inbound ledger and the respond run exist in the engine
  (`telegram_inbound/`, `phases/respond/`) but are not switched on in the vault.
- **The engine design already proposed** (David's review of Raven-Scout/Scout#179, 2026-08-10, taken up by the
  board ticket "Structured output: … tagged clarification questions"):
  - The session that writes a fact also marks the gap, inline, where the fact is:
    `[needs:<reason>: <the question>]`. Reason first, no `|`.
  - A closed list of reasons: `in-person`, `head-only`, `private-channel`, `pre-scout`, `ambiguous-record`. If
    no reason fits, it is not a question for the owner.
  - A mechanical harvester collects the markers
    (`\[needs:(in-person|head-only|private-channel|pre-scout|ambiguous-record):\s*([^\]]{8,})\]`). No
    classifier, no priority field; order by reason and file date.
  - Resolution is deletion: the edit that writes the answer into the note removes the marker, so git shows
    which kinds of question get answered.
  - The duty to mark sits in the shared KB-writing guidance, so briefing, consolidation, research and dreaming
    all do it. Each run counts live markers by reason and flags a reason that stays at zero.
  - A dismissed question goes on a stoplist, matched on topic and question, not on the file path.
  - The board ticket extends the tag to decisions waiting on the owner (the digest's "Input Needed") and to
    ambiguous classifications.
  - Nothing emits or reads the marker today: `[needs:` appears nowhere in the plugin on `de-scout-next` or
    `main`.
- **What that means for the app** (this replaces the separate question ledger an earlier version of these notes
  proposed):
  - There is no question record and no id. A question is a marker in a file; its identity is the file plus the
    marker text.
  - The app reads the harvester's output, as `--json` with a contract fixture: file, reason, question, and the
    passage around the marker. The prototype shows exactly these, plus the space, which comes from the path.
  - The prototype's "why it matters" line is the passage around the marker, not a separate field. The run that
    asked is not in the marker, so the prototype no longer shows it.
- **Still to settle:**
  - Where the app writes an answer so the next run finds it ("how answers flow back" is open in the ticket).
    Until the run consumes it, the question shows under "Answered, waiting for the next run".
  - "Ask me tomorrow" maps to the generator's one-run rotation; "Let Scout decide" has no equivalent and may
    simply be the stoplist.
  - A reason for decisions. The closed list covers knowledge gaps; two of the prototype's four questions are
    decisions ("Retire the weekly review?") and are shown with a `decision` reason that does not exist yet.
  - Connector failures are not questions. The earlier prototype had one ("Calendar failed again, reconnect or
    pause?"); it belongs in Health and is gone from Questions.
  - The tie to Telegram: a reply there should resolve the same marker.
- **Suggested answers are a later addition.** Nothing in the engine or the planned `[needs:<reason>: <question>]`
  tag carries answer options. The app shows the buttons only when a question has options, and the free-text
  field always. Logged on the Scout Next board as "Suggested answers on Scout's questions" (Nice to have).
- **Open:** the engine proposal as a GitHub issue draft should build on that comment, not start over.

### 3. A context note with a fixed shape

- **Prototype:** the modal shows a short summary, a grid of key facts (amount, due date, account, reference),
  a dated timeline of what each run found, and older detail folded away.
- **Today:** a context note (`action-items/context/<TAG>.md`) is free Markdown. Its frontmatter has `tag`,
  `title`, `created`, `updated`. The contract describes the body in prose: what this is, status, what blocks
  it, the evidence, links. It asks for a dated line (`- YYYY-MM-DD: …`) only in two cases: a past-due step
  down, and new evidence.
- **What the vault's notes look like** (373 notes, counted 2026-12-08):
  - 19 have dated lines at the top, in the form `- 2026-12-05 18:3x CET (dreaming): text`. The prototype's
    "What Scout found" timeline is those lines split into date, run type and text.
  - 303 have an `## Earlier narrative` heading and 97 have `## Carried detail`: old text moved out of the
    daily file as it was.
  - 27 follow the contract's shape (`## What and why`, `## Status`, `## Evidence`, `## Next step`).
  - So for most notes there is no timeline to show, and no summary or key facts anywhere.
- **Without engine work:** the modal can render the note's Markdown as it is, with proper type and spacing.
  That already fixes the readability problem.
- **Needed for the full design:**
  - A summary paragraph at the top of the note that runs keep current.
  - Key facts as frontmatter or a fixed block the app can read.
  - One dated entry per run, newest first, in a form the app can split (date, run type, text).
- **Open:** whether to change the note format, or have the engine return a parsed view of the note as JSON.

### 4. "Since the last run" has no contract

- **Prototype:** a card with one entry per run, newest open, older ones folded.
- **Today:** the section is in the vault's daily files but not in the plugin's fixed section list, and nothing
  in the plugin phases or the vault's brain files defines it. Runs appear to copy it from the previous day.
  The app has no section kind for it: its 🎯 heading is read as an old-style Today's Focus
  (`ActionItemsParser.swift:1019`), so it is drawn with the lightbulb and "ordered by weight".
- **Checked 2026-12-09** (plugin on this branch and `main`, the vault's `scout/` folder, the vault's history):
  - No code and no phase file writes or reads the section. The engine knows 🎯 only as the old Today's Focus
    heading (`render.py`: "older files and runs"), so the app and the engine's renderer both treat the section
    as a second Today's Focus.
  - The heading first appears in a morning-briefing commit of 2026-10-15. No rule change introduced it; runs
    keep it going by copying it.
  - Observed in six daily files (4 to 9 Dec), not defined anywhere: one entry per briefing or consolidation
    run, newest first; each entry's window runs from the previous successful run to its own time; entries are
    carried across days; 3 to 5 entries are kept; dreaming and research runs do not appear.
  - So only the top entry is "since the last run", and it is not tied to the daily briefing.
- **Needed:** either add the section to the contract with a fixed entry shape (run, time, window, text), or
  drop it from the file and build the card from data the engine already has (`scoutctl runs --json` for the
  runs, the run's wrap for the text).

## Smaller gaps

- **Workstreams exist in the engine but not in the vault.** An item's workstream is its `Topic:` line, with
  names in `action-items/topics.md` and `topic-names.md`. The vault's daily files from October to December and
  its backlog have no `Topic:` line, and neither names file exists. The workstream label and the Workstreams
  view stay empty until runs write the field. Cause not confirmed.
- **Today's Focus bullets carry no tag.** The contract calls them guidance, not action items. Opening the
  matching item from a bullet needs an optional `[#TAG]` on the bullet.
- **"New today" and "Changed today" badges.** No output carries them. What exists:
  - A carried item has `_(carried in from YYYY-MM-DD)_` on its line, which the app already parses into a
    "carried <date>" chip. An item without it is new today, if runs write the marker reliably.
  - `action_items/diff.py` compares two parses of a daily file and returns added, changed and removed items.
    Nothing exposes it per run. "This run" would mean diffing the file before and after the run's commits
    (the run ledger has `newest_commit` and `commits_in_window`).
- **Due labels.** The engine reads `due <date>` from the item body (`past_due.parse_due`), so "Today" or
  "Fri 11 Dec" is the app formatting a real date. A due time such as "before standup" has no field.
- **Meeting prep.** Supported as it is. The Meetings table has a Prep column that links each meeting to its
  dated file, `knowledge-base/<space>/meetings/<slug>/YYYY-MM-DD.md` (`plugin/phases/core/meeting-prep.md`), and
  a Status column. That file has Prep (since last session, open action items from last session, next session
  notes, suggested talking points), Notes and Synthesis. The prototype links each meeting to that file and shows
  it on its own page. The path also gives the meeting's space, so meetings need no engine work for spaces. The
  one-line prep summary under each meeting in the earlier prototype was invented and is gone. A meeting with no
  matched series has no file and shows "No prep file".
- **Meeting notes from the app.** The board ticket "Meetings section with prep view and note capture" asks for
  three things: a Meetings section of its own, a link from a meeting row to its prep file, and note capture into
  the file's `## Notes` block, which the synthesis step already reads. The prototype has all three: the link, a
  Meetings page (today's sessions, then each series with its dated sessions), and a meeting page that is the
  meeting's file in the knowledge-base editor as it works on `main` (`KBEditorView`): always rendered,
  double-click a section to edit the whole section (the current editor edits one paragraph or list item), Reload. Edits save continuously; there is no Save button and no
  "unsaved" state, which differs from the current editor (Save, ⌘S, a conflict alert). The Rich and
  Source modes are left out on purpose. The editor covers the Prep block only. Notes from the session
  have their own text area below it, saved continuously to the file's `## Notes` section with no button
  (open: when the app commits, since a commit per keystroke is too many; on idle or on leaving the page), and Synthesis is read
  only. No contract change is needed for that split: in the file, Prep, Notes and Synthesis are already three
  sibling sections. The one thing under Prep with "notes" in its name is "Next Session Notes (from inbox)":
  notes the owner saved in the series home file before the session, which prep pulls in. Open: rename that
  sub-section so it is not confused with the session's notes. All of it is supported today. Meeting files are in the knowledge base,
  and the app already edits knowledge-base files with `KnowledgeBaseFileWriter` (it refuses to overwrite a file
  that changed on disk and commits the edit). A series row shows only what the registry has (name, space,
  calendar match) plus a count of the dated files in its folder. Open: a run that regenerates prep must not
  overwrite the owner's edits; the phase creates the dated file only when it does not exist yet, but nothing
  states that an existing Prep block is left alone.
- **Sources of an item.** Supported as it is. The item line carries one `→ [[note]]` by the contract, the
  engine's parser collects every wikilink on the line and in the sub-bullets (`context_links`), and the context
  note links the project, topic and source notes. The prototype lists them in a Sources section under
  References. A source opens as a page in the same editor as a meeting file, with the item in the breadcrumb and
  an "Open in Knowledge Base" link. Today the app jumps to the Knowledge Base tab, with no way back to the item.
- **Done or Snooze with a comment.** Comments work today: `scoutctl action-items comment` writes a
  `  - <author>: text` sub-bullet under the item in the daily file, the app can edit and delete them, and a run
  treats the owner's comment as new evidence. `mark-done` and `snooze` take no comment, so "Done with the text in
  the box" is two writes (comment, then done). That works, but it is two commits and can half-fail. A
  `--comment` option on both commands would make it one write.
- **Done items that stay visible with a stamp.** The app decides this today. If the item should stay until
  the next run picks it up, the rule belongs in the contract so iOS behaves the same.

## For later, not engine work

- **A rich WYSIWYG editor.** Editing in the prototype follows the current app: double-click a piece and edit its
  Markdown. Eventually this should be a WYSIWYG editor everywhere the app edits a vault file. Ticket on the
  Scout Next board: "Rich WYSIWYG editor for notes, in place of editing raw Markdown" (Low).

## Supported as it is

- Reopening a done item: `mark-done` has an `undo` mode and the app has a Reopen operation
  (`ActionItemsWriter.swift`). Unsnoozing has no engine command; the app undoes a snooze by restoring the
  file's previous bytes, which only works right after the snooze. A later "Unsnooze" needs a command.
- Today's Focus as up to 5 bullets with a bold lead.
- Urgent, To Do and Watching lists.
- Personal items shown in the main list with a tag (the section tells the space).
- Recently Completed.
- Done, Snooze, Add comment, Launch Claude Code and Copy on an item.
- Finding the context note by tag.

## Placed since the first version of these notes

- **Scout Digest:** a card in the right rail, "What Scout did", and a full digest page behind it. Both show
  only what the contract defines: the summary sentence, Files to Review (the first three on the card, under
  "Needs your attention"; all of them on the page, each row opening its note) and the KB Growth text. No engine
  work needed.
  - Left out, because the digest is prose: counts as numbers and a split into corrected, updated and new
    lines. Those would need the digest to mark each line, which fits the "Structured output" ticket.
- **"Since the last run" is not in the prototype.** It exists only in one vault (section 4 above). Runs are
  listed in Health, from the run ledger.
- **"Your Input Needed"** goes with the Questions ticket.
- **Applied rules** (Scout's edits to its own brain files, last 7 days) needs no place in the app. The Changes
  page on `main` already lists every such change from git ("Every change"), with the reason, a verdict and Undo.
  The daily file's table comes from a vault script (`scout/scripts/applied-rules.py`) and is not in the plugin
  or the contract; its one extra column, "back-port owed", is about a dev setup.

- **Page header in place of the floating toolbar:** the current app's toolbar (day navigation, "Sections",
  Reveal in Finder, search) shares one strip with the window title, and its parts overlap. In the prototype
  each page has its own header, and its title is always the page's name. On the Daily Briefing the day
  follows the name on the same line at the same size ("Daily Briefing | Tuesday, December 8"), with week, quarter
  and the last run on the line below. On the right: search (filters the list as you type), day navigation, and a "⋯" menu with "Select
  items to copy", "Reveal in Finder" and "Open in Knowledge Base". Select mode shows checkboxes and a bar
  with "Select all shown" and "Copy with full context", as today. "Sections: All" is replaced by the Open /
  Snoozed / Done / All switch and the space filter. App work only.
  - **The header collapses on scroll.** At the top of the list it is full height (title and day, status
    line, filter row: 119 px in the prototype). Once the list is scrolled it folds to one 52 px row with a
    smaller title and day, search, day navigation and the menu; the filter row folds away and a chip names
    any filter that is not the default ("Work", "Snoozed", "Board"). Scrolling back to the top, or clicking
    the chip, brings the full header back. Reason: the briefing is a long list read daily, so the chrome
    should give the space back, while the day and search stay reachable. This is the macOS large-title
    pattern, so SwiftUI supports it. Kept for now (David, 2026-12-09), for the Daily Briefing only; the short
    pages keep a fixed header. Fallback if the shift proves distracting in use: the one-row header at all
    times, with the status line and filters as the first lines of the list.
- **Scrollbars:** the list and the right rail scroll on their own, and two permanent scrollbars side by side
  looked wrong. The prototype shows a pane's scrollbar only while the pointer is over that pane, thin and
  without a track. In the app this is the system's overlay scrollbar, so the SwiftUI views should not force
  scrollbars to stay visible. A user who sets macOS to "Always show scroll bars" will still see both.
- **Browsing earlier days:** previous and next day buttons in the Daily Briefing header, with "Today" to
  return. An earlier day shows that day's file: focus, items, meetings of that day and its digest. A day
  without a file gets an empty state. The day label opens a calendar to pick a day directly; days that
  have a file are shown in bold. The current app has the same controls (`DatePickerToolbarItem`) and the
  same empty state; marking the days that have a file is new. No engine work
  needed, one daily file per day already exists.
  - **Decided (David, 2026-12-09): an earlier day is read only**, with a line saying so and a link to today.
    Items are carried forward, so today's file is the place to change them. This changes the current app,
    which submits Done, Snooze and comments against the displayed day (`ActionItemsView`,
    `writer.submit(op, displayedDate:)`). App work only. Open for the implementor: whether the item page
    opened from an earlier day offers "Open on today" when the item still exists there.

## To decide

- **Sections that runs invent.** A run can add a section the contract does not have, as happened with "Since
  the last run". What the app does today (`ActionItemsParser.kindFor`): it picks a section's kind from the
  heading's emoji, and anything it does not know becomes a neutral section, drawn with its heading and its
  lines. So an invented section is shown, at its place in the file. If it reuses a known emoji it is taken for
  that section: 🎯 made "Since the last run" a second Today's Focus. The redesign has no fixed place for an
  unknown section, since the Daily Briefing is built from known ones.
  - **Decided for the app (2026-12-09):** unknown sections go into one expandable block at the end of the list,
    "Also in today's file", folded by default, with a count. Open, it shows each section's heading and lines
    as written, with no item behaviour. Hidden when there are none. No engine work needed.
  - Two details for the implementor: a section counts as unknown by its full heading, not only its emoji, so a
    reused emoji (🎯) no longer passes as a known section; and the block is view-only.
  - **Direction for the engine (David, 2026-12-09):** drift may be wanted. A run may add a section outside the
    contract, but it should know it is doing so and justify it. Not designed yet. A sketch:
    - **Decided (David, 2026-12-09): the reason is stated once, in Changes.** Adding a section outside the
      contract is a change to how Scout works, so the run records it as one change with its reason, and it
      shows on the Changes page with the others. The daily file does not carry the reason. This also settles
      the section's life: on the Changes page it gets a verdict, can be undone, or can be proposed for the
      contract, like any other change.
    - The contract names its fixed sections as the standard set and says a run may add another one only by
      recording that change.
    - The lint knows the standard set. A heading outside it with no recorded change fails the commit, with a
      message that tells the run to record the change or drop the section.
    - An added section must not reuse a standard section's emoji.
    - The app's "Also in today's file" block shows which run added a section and links to its entry in
      Changes; a section with no entry is marked.
    - Open: how the changes map learns about it. Today it is built from git commits to the brain files
      (`scout/changes/report.py`); a section added to a daily file is not such a commit, so this needs either
      a recorded entry or a rule in a brain file that the run adds. Also the same rule for invented parts
      inside a standard section, which was not checked.

- **Stop writing "Applied rules" into the daily file?** The Changes page covers the same changes, so the table
  the vault script (`scout/scripts/applied-rules.py`) adds between Recently Completed and the digest may no
  longer be needed. Before removing it, check what else reads it: the table's own note says a pre-flight check
  in the brain file (Step 0.6, `[APPLIED RULES]`) refers to it, and it is the only place the "back-port owed"
  column lives. This is a vault and brain-file change, not an app change. Not decided; the vault is untouched.

## Not placed in the prototype yet

- Parked.
- Run notes and connector availability (probably Health).
- The backlog link.

## Other places that already say "needs you" (from `origin/main`)

The Questions page should not become a fourth list of things waiting on the owner. `main` already has:

- Sessions: sessions that ended on a question ("N need you").
- Lab: a "Needs you" group of research threads (`LabListModel`).
- Changes: a "needs your OK" strip for changes Scout wants to make to itself (`NeedsOKStrip`).

Open: whether Questions shows only run questions, or one count across all four with a link to each page.
