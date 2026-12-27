# Questions Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A run marks what it needs from the owner, the engine collects the marks, and the macOS app shows them on a Questions page where the owner answers, snoozes, hands the choice back to Scout or dismisses.

**Architecture:** A question is an inline marker in a vault note; it has no record of its own. The engine (`scoutctl questions`) is the only reader of markers and the only writer of the two files that carry the owner's side: the answers inbox (`inbox/answers.md`, read by the next run) and a small state file for snooze and the stoplist. The app reads one JSON document and calls engine verbs, then commits what they changed, as the Lab does. Runs resolve a question by writing the fact into the note and deleting the marker.

**Tech Stack:** Python 3 (Typer CLI, pytest) under `plugin/engine`; SwiftUI and Swift Testing under `apps/macos`; phase Markdown under `plugin/phases`.

**Spec:** `design/app-redesign/engine-work.md` section "### Questions", the prototype `design/app-redesign/prototype/index.html` (set `SHOW_QUESTIONS=true`), the board ticket "Questions: Scout asks the owner in the app, and the engine marks and collects the questions", and David's four decisions of 2026-12-14 (quoted under Design).

## Global Constraints

- The live vault `/Users/esner/Scout` is read-only. Try things on a temporary vault or on `/Users/esner/Scout/.claude/worktrees/scout-questions-5e852b`.
- No push, no PR, no issue without asking David. PR target, when he says so: `de-scout-next`.
- Commits sit on top of the Daily Briefing commits; never amend those. No AI attribution trailers.
- An engine + app change is one commit. Contract fixtures are generated with `SCOUT_REGEN_CONTRACT=1` and byte-copied, never hand-edited.
- Fixtures and test strings are anonymized: Alex / Priya / Sam, `PROJ-1234`, `example-org/<repo>`.
- No em-dashes in any text. Changelog and other human-facing text gets a humanizer pass.
- Use `CONTEXT.md` terms: run, vault, space, context note, daily action-items file, digest. New terms are added to `CONTEXT.md` in Task 4.
- App UI uses `DS.*` tokens and the existing page parts (`BriefingPageFrame`, `SpaceChip`, `ThinScrollView`, `AskBar`); the prototype is the visual target.
- Engine tests: from `plugin/engine`, `~/Projects/scout-next/plugin/.venv/bin/python -m pytest <files>`. App tests: from `apps/macos`, `xcodebuild -scheme Scout -destination 'platform=macOS' -derivedDataPath <dir> test -only-testing:ScoutTests/<Suite>`, one run at a time, with `caffeinate -d -i -u` running.

## Design

David's decisions (2026-12-14), binding:

1. Answers go to an answers inbox file, not into notes. The next run writes the fact and removes the marker.
2. The Questions page shows only Scout's questions (markers, and "Your Input Needed" digest rows while they exist).
3. "Ask me tomorrow" hides a question for a day. "Let Scout decide" tells the next run to pick the most likely answer and record that it guessed. Dismissing puts the question on a stoplist.
4. A run may ask for a decision too, and questions are categorized in a closed, two-level list.

### D1. Kinds and reasons (needs David's OK)

One marker word. The reason is from one closed list, and each reason belongs to exactly one kind, so the kind is never written.

| Kind | Reason | Label in the app | When a run uses it |
|---|---|---|---|
| `gap` (Knowledge gap) | `in-person` | Said in person | It was said in a room or on a call Scout has no record of. |
| | `head-only` | Only you know | It exists only in the owner's head: an intention, a preference, a reason. |
| | `private-channel` | Outside Scout's reach | It is in a tool or account Scout is not connected to. |
| | `pre-scout` | Before Scout | It happened before Scout's records begin. |
| | `ambiguous-record` | Records disagree | Two sources contradict each other and neither wins. |
| `decision` (Your decision) | `go-ahead` | Needs your go-ahead | Scout would do one specific thing and needs a yes or no. |
| | `pick-one` | Your choice | There are options Scout cannot rank. |
| | `keep-or-drop` | Keep or drop | Whether an action item, a recurring task or a watch is still wanted. |
| | `standing-rule` | Your rule | How Scout should treat a kind of case from now on. |

A consequential claim Scout is unsure of still goes to the review queue, not into a marker: a marker asks, the review queue proposes. Connector failures stay in Health.

### D2. Marker syntax (needs David's OK)

```
[needs:<reason>: <the question>]
[needs:<reason> by <YYYY-MM-DD>: <the question>]
```

- `by <date>` is optional and only for a question that stops mattering on a date the run knows (a payment due, a meeting). It is not a priority. The next run after that date drops the marker or rewrites the question.
- Written inline, at the end of the sentence, bullet or table cell it is about. One marker per question.
- The question is one line, 8 to 300 characters, ends with `?`, and can be read on its own (the app shows it away from the note). It may hold `[[wikilinks]]` and action item tags `[#TAG]`; it holds no other `[` or `]` and no `|`.
- Regex: `\[needs:(<reasons>)(?: by (\d{4}-\d\d-\d\d))?:\s*((?:[^\[\]|\n]|\[\[[^\[\]\n]*\]\])+)\]`; an impossible date is malformed. Anything else starting `[needs:` is reported as malformed, never silently dropped.
- Markers inside fenced code or inline code are not questions. Nor are markers under any `archive/` folder.
- Where markers count: `knowledge-base/**/*.md`, `action-items/context/*.md` and `scout/records/**/*.md`. Not the daily action-items files (they are rewritten every day), not `scout/brain/`, not archives.
- Resolution is deletion: the edit that writes the answer removes the marker.

### D3. Identity

`id = "q-" + first 12 hex of sha256("<vault-relative file>\n<normalized question>")`, where normalizing lowercases, strips everything but letters and digits, and collapses spaces. The reason is left out, so re-classifying keeps the id. Two equal markers in one file are one question. A reworded or moved question is a new question; the stoplist also keeps the wording, and the run instructions tell a run to read it before asking (D7), which covers rewording.

A digest row has no file that lasts, so its id hashes `"digest\n<normalized row text>"` and stays the same from day to day while the wording does.

### D4. The answers inbox: `inbox/answers.md`

New layout key `answers_inbox` = `inbox/answers.md` (tracked, user input). Written only by `scoutctl questions`; a run removes an entry once it has acted on it; git keeps the history. Format:

```markdown
# Answers

<!-- scout:answers v1 - written by `scoutctl questions`; a run removes an entry once it has acted on it -->

## q-3f9a1c2b7d10 · answer · 2026-12-14 10:32
- file: knowledge-base/work/projects/client-renewals.md
- reason: ambiguous-record
- question: Who owns the renewal thread now: Priya or Sam?

> Priya, since 3 Dec.

## q-77c01de4a9b2 · decide · 2026-12-14 10:40
- file: knowledge-base/svj/projects/reserve-account.md
- reason: pick-one
- question: Which bank should hold the new reserve account?

## q-0b5e6a1f33c8 · dismiss · 2026-12-14 10:41
- file: action-items/context/TAXDUE.md
- reason: private-channel
- question: Did you already pay the older balance?
```

Three verbs: `answer` (the owner's words, every line block-quoted so text cannot forge an entry), `decide` (Scout picks), `dismiss` (remove the marker and do not ask again). A second verb on the same question replaces its entry. Writes on a layout v1 vault are refused with "upgrade the vault first"; listing works on both.

### D5. State: `.scout-state/questions.json`

Engine-owned, tracked, never read by a run directly. `{"schema_version": 1, "snoozed": {"<id>": "<YYYY-MM-DD>"}, "stoplist": [{"id", "file", "question", "dismissed": "<date>"}]}`. A snooze ends on its date without a write. A stoplisted id is never listed as open, even if a run writes the marker again; it is listed under `reasked`, so the run sees it broke the rule.

### D6. `scoutctl questions`

- `questions list [--json]`: the collector. `--json` is the app's contract, `schema_version: 1`:

```json
{
  "schema_version": 1,
  "kinds": [{"key": "gap", "label": "Knowledge gap", "reasons": [{"key": "in-person", "label": "Said in person"}]}],
  "counts": {"open": 3, "snoozed": 1, "waiting": 2},
  "questions": [{
    "id": "q-3f9a1c2b7d10", "source": "marker", "kind": "gap", "reason": "ambiguous-record",
    "question": "Who owns the renewal thread now: Priya or Sam?",
    "file": "knowledge-base/work/projects/client-renewals.md", "line": 14, "heading": "People",
    "passage": "Slack says Priya took the thread over on 3 Dec; the issue is still assigned to Sam.",
    "space": "work", "about": "RENEW", "due": null,
    "asked_at": "2026-12-11T11:08:33+01:00", "asked_by": "morning-consolidation",
    "state": "open", "snoozed_until": null, "answer": null
  }],
  "malformed": [{"file": "...", "line": 3, "text": "[needs:unsure: ...]"}],
  "reasked": []
}
```

  `state` is `open`, `snoozed`, or one of `answered`, `deciding`, `dismissed` (an inbox entry waits for the next run; `answer` then holds `{"text", "at"}`). `passage` is the paragraph, bullet or table row holding the marker, with the marker cut out, capped at 600 characters. `about` is the action item tag: the context note's name, else the first `[#TAG]` in the question, else in the passage, else null. `due` is the marker's `by` date or null. `asked_at` and `asked_by` come from the commit that added the marker (`git log -S<marker> --format=%aI%x09%s`, the oldest hit; `asked_by` is the subject's first word when it is followed by ` [HH:MM`, else null, as for a commit by the owner); both null in a vault without git or for an uncommitted marker. They are cached in `.scout-cache/questions-asked.json` by question id once found, so each committed marker costs one git search ever. Open questions sort by `due` (earliest first, none last), then `asked_at` (oldest first). A question open 7 days or more carries `"stale": true`. `source` is `marker` or `digest` (a row of today's `### Your Input Needed` table whose text matches no marker; kind `unsorted`, reason `digest`, label "From the digest"). An inbox entry whose marker is already gone is still listed until the run removes the entry. Without `--json`: counts by reason and one line per open question, no passages (this is what a run reads).
- `questions answer <id> --text <t>`, `questions decide <id>`, `questions dismiss <id>`, `questions snooze <id> [--until <date>]` (default tomorrow), `questions reopen <id>` (drops the snooze, the inbox entry and the stoplist row, whichever exist). Each prints `{"schema_version": 1, "changed": ["<vault path>", ...]}` with `--json`, takes a file lock, writes atomically, and never commits (the app commits, as with `scoutctl lab`). An unknown id exits 2 with "that question is no longer there".

### D7. What runs are told (phases)

- `phases/core/write-protocol.md`, every run type: the duty to mark, the syntax, the reason table, "check `scoutctl questions list` before asking: never ask what is open or on the stoplist, in any wording", and "a marker asks, the review queue proposes", and "add `by <date>` only when the question stops mattering on a known date; after that date, drop the marker or rewrite the question".
- `phases/core/inbox-processing.md`, a new block "Process Answers" (briefing, consolidation, dreaming): read `inbox/answers.md`; for `answer` write the fact where the marker sits, in the note's own voice, and delete the marker; for `decide` pick the most likely answer, write it with the new `[assumed]` verification marker and list it in the digest under "Decided for you"; for `dismiss` delete the marker and write nothing; then remove the entry. An answer that arrives another way (Telegram, `inbox/inbox.md`) resolves the marker the same way.
- `phases/core/kb-management.md`: `[assumed]` joins the verification levels.
- `phases/core/action-items.md` and `phases/modes/kb-deep-work.md`: "Your Input Needed" becomes one row per open marker with the question copied word for word, so the app can match row and marker and show each once. Run notes get the live count by reason from `scoutctl questions list`.

### D8. The app

- Sidebar: **Questions** between Daily Briefing and Meetings, badge = open count, no ⌘-digit (all nine are taken; Go menu entry without a key).
- Questions page (prototype `renderQ`): header with the subtitle "What Scout could not decide without you. Answer here; the next run reads it."; a kind filter (All, Knowledge gaps, Decisions) and the existing space filter; sections **Open** (cards: question, passage, reason label, "about #TAG", "Write an answer…" opening the inline box), **Snoozed** (with Ask now) and **Answered, waiting for the next run** (the answer quoted, an ANSWERED / SCOUT DECIDES / DISMISSED stamp, Undo while the entry is still there). No suggested-answer buttons (later ticket).
- Question page on the page stack (prototype `openQ`): crumbs and Back; title, space chip, "Question" chip, reason label; the note box (file path, passage, "Open the note ›"); the "About this action item" row for a context note; the answer field; the bar: Send answer (⌘↩), Ask me tomorrow, Let Scout decide, Don't ask again. The Ask bar's context is "this question".
- Daily Briefing, today only: the **Scout is asking** block between Today's focus and the sections (prototype `.asks`): up to five open questions in the current space filter, each with the inline Answer box, and "All questions ›".
- Every card and the question page show "asked by the 11:00 consolidation, 3 days ago" (or "asked 3 days ago" with no run name), a due label "by Fri" in the action items' due style, and an "open for a week" note when `stale`.
- Old engine (no `questions` command): the page says a newer engine is needed, as the Lab does; the sidebar row stays, the block is hidden.

### Not in this plan

Suggested answers; answering from Telegram as engine work (only the instruction line above); a combined "needs you" count; converting today's digest rows into markers in the live vault (the next runs do that once the brain skills carry the rule).

## Review Focus

1. A marker quoted in code or in documentation about the syntax (fenced or inline code, `scout/brain/`) must not become a question. Tests in Task 1.
2. A question holding `[[Priya]]` or a stray `]`/`|` must parse or be reported as malformed, never cut short. Tests in Task 1.
3. An answer with several lines, a `## ` line or a `- file:` line must not forge or break an inbox entry. Test in Task 2.
4. A question that disappears between list and answer (a run resolved it) must fail with a clear message and a reload, not write an orphan. Tests in Tasks 3 and 5.
5. A run rewriting `inbox/answers.md` while the app appends must not lose either side: lock, atomic write, and a failed app commit counts as written. Tests in Tasks 2 and 5.

Also checked in Task 3: when a scheduled run calls `questions list --json`, passages from notes its read gate would refuse are left out (the app always gets them).

---

### Task 1: Marker grammar and collector (engine)

**Files:**
- Create: `plugin/engine/scout/questions/__init__.py`, `plugin/engine/scout/questions/markers.py`, `plugin/engine/scout/questions/collect.py`
- Test: `plugin/engine/tests/unit/test_questions_markers.py`, `plugin/engine/tests/unit/test_questions_collect.py`

**Interfaces (produces):**
- `markers.KINDS: tuple[Kind, ...]` (`Kind(key, label, reasons: tuple[Reason(key, label), ...])`), exactly the D1 table plus `unsorted/digest`; `markers.kind_of(reason: str) -> str`.
- `markers.find(text: str) -> tuple[list[Marker], list[Malformed]]` with `Marker(reason, question, line, start, end)`, `Malformed(line, text)`; skips fenced and inline code.
- `markers.question_id(file: str, question: str) -> str` and `markers.digest_id(text: str) -> str` (D3).
- `Marker` also carries `due: date | None`.
- `collect.collect(vault: Path) -> list[Found]` with `Found(id, source, kind, reason, question, file, line, heading, passage, space, about, due, asked_at, asked_by)`, sorted by file then line; `collect.malformed(vault) -> list[...]`.

- [ ] **Step 1:** Write `test_questions_markers.py`: each of the nine reasons parses and maps to its kind; `[[Priya]]` inside a question parses whole; a question of 7 characters, one without `?`, an unknown reason, a `|`, a nested `[x]` are each malformed; a marker in a fenced block and one in backticks yield nothing; two markers on one line give two; `by 2026-12-19` parses to a date and `by 2026-02-30` is malformed; `question_id` is stable across case, punctuation and spacing, differs by file, and ignores the reason.
- [ ] **Step 2:** Run it; expect import failure.
- [ ] **Step 3:** Implement `markers.py`.
- [ ] **Step 4:** Write `test_questions_collect.py` on a temp v2 vault with spaces `work`, `personal`: a marker in a project page gives `space: work`, the nearest heading and the paragraph without the marker; a marker in a table cell gives that row's cells joined; one in `action-items/context/TAXDUE.md` gives `about: "TAXDUE"` and the note's frontmatter `space:` if set; a marker in a daily file, in `scout/brain/SKILL.md` and in `action-items/archive/` is not collected; two equal markers in one file are one; a `### Your Input Needed` table in today's daily file yields `source: digest` rows, minus a row whose text equals an open marker's question; a passage over 600 characters is cut at a word with `…`; a project-note marker whose passage holds `[#RENEW]` gets `about: "RENEW"`; in a git vault, a marker committed as `morning-consolidation [11:0x]: …` gets that commit's time and `asked_by: "morning-consolidation"`, one committed as `fix typo` gets `asked_by: null`, an uncommitted one gets both null, and a second collect runs no git search (count the calls).
- [ ] **Step 5:** Implement `collect.py` (prefilter files on the bytes `[needs:`; space from the path via `layout`).
- [ ] **Step 6:** Run both files; `ruff check`, `mypy scout/questions`. Commit `feat(engine): question markers and their collector`.

### Task 2: Answers inbox, state and layout key (engine + app pin)

**Files:**
- Create: `plugin/engine/scout/questions/inbox.py`, `plugin/engine/scout/questions/state.py`
- Modify: `plugin/engine/scout/layout.py` (key `answers_inbox`, the README line), `apps/macos/Scout/Shell/VaultLayout.swift`, `apps/macos/ScoutTests/Engine/VaultLayoutContractTests.swift`
- Regenerate + copy: `vault-layout.json` (both copies)
- Test: `plugin/engine/tests/unit/test_questions_inbox.py`, `test_questions_state.py`

**Interfaces (produces):**
- `inbox.Entry(id, verb, at, file, reason, question, text)`; `inbox.read(vault) -> list[Entry]`; `inbox.put(vault, entry) -> Path` (replaces an entry with the same id); `inbox.drop(vault, id) -> bool`; `inbox.render(entries) -> str`.
- `state.load(vault) -> State`; `state.snooze(vault, id, until: date)`, `state.unsnooze(vault, id)`, `state.stop(vault, found)`, `state.unstop(vault, id)`; `State.snoozed_until(id, today) -> date | None`; `State.stopped(id) -> bool`.
- `layout` key `answers_inbox`; Swift `VaultLayout.answersInbox = "inbox/answers.md"`.

- [ ] **Step 1:** Tests for `inbox`: `render` then `read` round-trips the three verbs; the D4 sample parses to three entries; an answer of three lines holding `## q-x · answer` and `- file: z` round-trips as text and adds no entry; `put` on an existing id replaces it and keeps the others' bytes; `drop` of the last entry leaves the header; a hand-edited file with an unreadable section keeps that section's bytes on the next `put`; `put` on a v1 vault raises with "upgrade the vault first"; two `put`s from two processes both land (lock).
- [ ] **Step 2:** Tests for `state`: a snooze until tomorrow is reported today and gone tomorrow; `stop` then `stopped`; an unreadable file raises a clear error and is not overwritten; a missing file is empty state.
- [ ] **Step 3:** Implement both with `scout.safe_write` and a lock file under `.scout-state/`.
- [ ] **Step 4:** Add the layout key, regenerate `vault-layout.json` (`SCOUT_REGEN_CONTRACT=1 ... tests/unit/test_vault_layout_contract.py`), `cp` it to `apps/macos/ScoutTests/Fixtures/`, add `VaultLayout.answersInbox` and its pin.
- [ ] **Step 5:** Run the engine tests above plus `test_vault_layout_contract.py` and the layout tests; run the app's `VaultLayoutContractTests`. Commit `feat: the answers inbox and question state, with the layout key` (one commit, both subtrees).

### Task 3: `scoutctl questions` and its contract (engine + app model)

**Files:**
- Create: `plugin/engine/scout/questions/report.py`, `plugin/engine/scout/questions/cli.py`; `apps/macos/Scout/Questions/Questions.swift`
- Modify: `plugin/engine/scout/cli.py` (register the group), `.github/workflows/contract.yml` (byte-compare `questions.json`, copied from the `vault-layout.json` step), root `CLAUDE.md` and `plugin/CLAUDE.md`, `apps/macos/CLAUDE.md` (the fixture bullets)
- Generate + copy: `plugin/engine/tests/fixtures/contract/questions.json` to `apps/macos/ScoutTests/Fixtures/questions.json`
- Test: `plugin/engine/tests/unit/test_questions_contract.py`, `test_questions_cli.py`; `apps/macos/ScoutTests/Questions/QuestionsContractTests.swift`

**Interfaces:**
- Consumes Task 1 and 2.
- Produces `report.document(vault, *, today, for_run: bool) -> dict` (D6) and the six commands. Swift: `QuestionsDocument: Decodable` with `kinds`, `counts`, `questions: [Question]`, `malformed`; `Question(id, source, kind, reason, question, file, line, heading, passage, space, about, due, askedAt, askedBy, stale, state: QuestionState, snoozedUntil, answer)`; `QuestionsDocument.parse(_ data: Data) throws`, refusing a `schema_version` other than 1.

- [ ] **Step 1:** `test_questions_contract.py`, in the style of `test_vault_layout_contract.py`: a vault builder with one question of every state, both kinds, a digest row, a context-note question, a private-space question, one malformed marker, clock frozen at `2026-12-14 10:00`; the command output equals the canonical fixture; no absolute path and no real name in it.
- [ ] **Step 2:** `test_questions_cli.py`: `answer` then `list --json` shows `answered` with the text; `decide`, `dismiss`, `snooze`, `reopen` each move the state and print `changed`; a second verb replaces the first; an unknown id exits 2 with "no longer there"; `dismiss` then a re-written marker is not open and is listed under `reasked`; plain `list` prints counts by reason and no passage; with `for_run` a passage from a note the read gate refuses is `null`.
- [ ] **Step 3:** Implement `report.py` and `cli.py`; register in `scout/cli.py` beside the lab group. Decide `for_run` with `scout.kb.live_run.commit_source_now`.
- [ ] **Step 4:** Regenerate the fixture, copy it, add the `contract.yml` step and the `CLAUDE.md` bullets.
- [ ] **Step 5:** Write `QuestionsContractTests.swift` pinning the fixture's counts, one question per state, the kinds table and the refusal of `schema_version: 2`; implement `Questions.swift`.
- [ ] **Step 6:** Run the engine files, `ruff`, `mypy`, and the app suite `QuestionsContractTests`. Commit `feat: scoutctl questions, with its contract fixture and the app's model`.

### Task 4: Run instructions, glossary and eval seed (plugin)

**Files:**
- Modify: `plugin/phases/core/write-protocol.md`, `inbox-processing.md`, `kb-management.md`, `action-items.md`, `plugin/phases/modes/kb-deep-work.md`, `CONTEXT.md`, `design/app-redesign/engine-work.md` (the Questions section now says what was built), `plugin/engine/tests/unit/test_brain_size_budget.py` (pins, with the measured growth in the comment)
- Create: an eval seed in `plugin/engine/tests/eval/scenarios/busy-weekday/` (a note with a fact only the owner knows, and an `inbox/answers.md` with one answer) and `plugin/engine/tests/eval/harness/checks/questions.py`; `plugin/changelog.d/scout-questions-fb14fa.added.md`
- Test: `plugin/engine/tests/unit/test_phase_questions.py`, `test_eval_questions.py`

- [ ] **Step 1:** `test_phase_questions.py`: SKILL, DREAMING and RESEARCH assembled from the phases each hold the marker rule and the nine reasons exactly as `markers.KINDS` lists them (the test builds the expected list from the code, so the two cannot drift); SKILL and DREAMING hold "Process Answers"; no assembled brain skill holds a live marker outside code.
- [ ] **Step 2:** Write the phase text per D7, as short as it can be said. Every example marker sits in backticks.
- [ ] **Step 3:** `checks/questions.py` with tier-0 tests in `test_eval_questions.py`: after a run, the seeded answer's marker is gone, its entry is gone, and the seeded gap carries a well-formed marker.
- [ ] **Step 4:** Add to `CONTEXT.md`, under a new "### Questions": **Question** (avoid: input needed; a lab thread's question is a "lab question"), **Question marker**, **Kind** and **Reason**, **Answers inbox** (avoid: a bare "inbox"), **Stoplist**.
- [ ] **Step 5:** Run the phase tests, `test_brain_size_budget.py`, the eval tier-0 tests and `python -m scout.scripts.changelog check`. Humanizer pass on the fragment. Commit `feat(plugin): runs mark their questions and read the answers inbox`.

### Task 5: The app's question store and writer

**Files:**
- Create: `apps/macos/Scout/Questions/QuestionsService.swift`, `QuestionsWriter.swift`
- Modify: `apps/macos/Scout/Shell/AppState.swift` (own the service, `questionsBadge`), `MainWindowView.swift` (`SidebarItem.questions`, the page slot), `SidebarView.swift` (badge), `GoCommands.swift`
- Test: `apps/macos/ScoutTests/Questions/QuestionsServiceTests.swift`, `QuestionsWriterTests.swift`, and the sidebar and Go command tests that list every page

**Interfaces (produces):**
- `QuestionsService` (`@MainActor`, modeled on `LabService`): `document: QuestionsDocument?`, `availability: QuestionsAvailability` (`loading, ready, engineTooOld, engineUnavailable, failed(String)`), `open`, `snoozed`, `waiting: [Question]`, `refresh() async`, `start()`. Re-reads on file events under `knowledge-base/`, `action-items/`, `inbox/` and `.scout-state/questions.json`.
- `QuestionOp`: `.answer(id, text)`, `.decide(id)`, `.dismiss(id)`, `.snooze(id)`, `.reopen(id)`; `QuestionsWriter.run(_ op) async -> Result<VaultChange, WriteProblem>` (snapshot the files in `changed`, run the verb, commit through `appEditGit` with a message like `Answer a question: <first 60 characters>`, register Undo), modeled on `LabWriter`.

- [ ] **Step 1:** `QuestionsServiceTests` with a fake `ProcessRunner`: the fixture loads and splits into open, snoozed and waiting; "No such command 'questions'" gives `engineTooOld`; a failed read keeps the last document; a file event under `inbox/` triggers one re-read.
- [ ] **Step 2:** `QuestionsWriterTests`: each op runs the exact arguments; a commit failure returns the change with `commitFailed` set; exit 2 maps to a `WriteProblem` saying the question is no longer there, and the service reloads; Undo restores the inbox file's bytes.
- [ ] **Step 3:** Implement both; wire `AppState`, the sidebar item (work pages, after `.actionItems`), badge and Go command (`goShortcutKey` nil). A placeholder page is fine until Task 6.
- [ ] **Step 4:** Run the two suites plus `AccessibilityFoundationTests` and the sidebar tests. Commit `feat(app): a store and writer for Scout's questions, and the sidebar row`.

### Task 6: The Questions page

**Files:**
- Create: `apps/macos/Scout/Questions/QuestionsView.swift`, `QuestionCard.swift`, `AnswerBox.swift`, `QuestionsListModel.swift`
- Test: `apps/macos/ScoutTests/Questions/QuestionsListModelTests.swift`, `QuestionsViewTests.swift`

**Interfaces (produces):** `QuestionsListModel` (pure): `sections(document:, kind: String?, space: String?) -> [Section]` with Open grouped by kind in the document's order, then Snoozed, then Waiting; `stamp(for: Question) -> String`; `AnswerBox(text: Binding<String>, onSend:, onCancel:)` (Return sends, Escape cancels, Send disabled while empty), reused by Tasks 7 and 8.

- [ ] **Step 1:** `QuestionsListModelTests`: grouping and order; the kind and space filters; empty state copy "Nothing open. Scout will ask here when it needs you."; stamps ANSWERED, SCOUT DECIDES, DISMISSED; the asked line reads "asked by the 11:00 consolidation, 3 days ago" and "asked 3 days ago" without a run; a due question shows "by Fri" and sorts first; a digest question sits under "From the digest".
- [ ] **Step 2:** Implement the model, then the views against the prototype (`.qitem`, `.ansbox`, section heads with counts). Opening a card pushes the question page (Task 7's route; until then a no-op).
- [ ] **Step 3:** `QuestionsViewTests` (hosted, as `MeetingsView`'s tests are): the page shows the three sections from the fixture; "Write an answer…" opens the box and Send calls `.answer`; the old-engine state shows its message.
- [ ] **Step 4:** Run the suites; build Scout Dev on a temp vault and compare with the prototype on screen (screenshot both). Commit `feat(app): the Questions page`.

### Task 7: The question page

**Files:**
- Create: `apps/macos/Scout/Questions/QuestionPage.swift`, `QuestionPageKeys.swift`
- Modify: `apps/macos/Scout/ActionItems/BriefingStack.swift` (`BriefingRoute.question(String)`), `BriefingStackPages.swift`, `ActionItemsView+Pages.swift` and `MeetingsView.swift` where routes are drawn, `Views/AskBar.swift` context ("this question": file path, line, the question)
- Test: `apps/macos/ScoutTests/Questions/QuestionPageTests.swift`, additions to `BriefingStackTests`

- [ ] **Step 1:** Tests: pushing `.question(id)` twice is one page; the crumbs read "Questions › <question>" from the Questions page and "Daily Briefing › Scout is asking › <question>" from the block; a question gone from the document shows "Scout no longer asks this" with Back; ⌘↩ sends; the bar's four actions call the four ops and pop the page; "Open the note ›" pushes `.note(file)`; the context-note row pushes `.item` for `about`; the Ask bar prompt names the file and the question, never the passage text.
- [ ] **Step 2:** Implement per D8 and the prototype's `openQ`.
- [ ] **Step 3:** Run the suites and check on screen. Commit `feat(app): a page for each question, with answer, snooze, let Scout decide and dismiss`.

### Task 8: "Scout is asking" on the Daily Briefing

**Files:**
- Create: `apps/macos/Scout/Questions/AskingBlock.swift`
- Modify: `apps/macos/Scout/ActionItems/ActionItemsView.swift` (the slot under Today's focus), `BriefingLayout.swift` if it owns the order
- Test: `apps/macos/ScoutTests/Questions/AskingBlockTests.swift`

- [ ] **Step 1:** Tests: hidden with no open question, on an earlier day, and on an old engine; at most five rows, in the document's order, within the space filter; the count reads "N open" for all open ones; Answer toggles the inline box and only one is open at a time; "All questions ›" selects the Questions page.
- [ ] **Step 2:** Implement against the prototype's `.asks` (`DS` cobalt wash, the rule between rows).
- [ ] **Step 3:** Run the suite and the Daily Briefing layout suites; check on screen. Commit `feat(app): the Daily Briefing shows what Scout is asking`.

### Task 9: Changelog, whole-branch review, final run

- [ ] **Step 1:** `apps/macos/changelog.d/scout-questions-fb14fa.added.md`, humanizer pass.
- [ ] **Step 2:** End to end on the vault worktree copy: write two markers by hand, answer one and let Scout decide the other in Scout Dev, check `inbox/answers.md`, the commit, Undo, snooze and dismiss. Do not start a real run.
- [ ] **Step 3:** Whole-branch review of `efb7939ff..HEAD` by a fresh reviewer; verify each finding before acting on it.
- [ ] **Step 4:** Final targeted run: the engine files of Tasks 1 to 4, the contract checks `contract.yml` runs, and the app suites under `ScoutTests/Questions` plus those touched. Report what was not verified (a real run acting on an answer needs a model and is only covered by the eval seed, which runs locally on David's login).
