# The Lab, Plan 3: the app's Lab tab

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Replace the macOS app's Research tab with a Lab tab. The owner can follow each research
thread (its question, what is understood, open questions, experiments and timeline) and steer
it: approve, reject, pause, resume, close, reopen, comment, veto and stop. Every write goes
through `scoutctl lab`.

**Architecture:**
- **One parser.** The app reads the lab only through `scoutctl lab list --json` and
  `scoutctl lab show <slug> --json` (spec §14a). It decodes them into Codable types pinned by
  the engine's canonical contract fixtures. One small engine change comes first: each list row
  says whether Scout proposes closing it.
- **A read store and a writer.**
  - `LabService` re-reads the list when files under `knowledge-base/lab/` change, the way
    `RunLedgerService` re-reads `scoutctl runs --json`.
  - `LabWriter`, an actor like `ActionItemsWriter`, runs one owner verb, snapshots the thread's
    files before and after, commits the files that changed, and returns a `VaultChange` for
    Edit ▸ Undo.
- **Pure presentation logic** (the groups, row progress text, markers and the badge) lives in
  `LabListModel`, apart from the views, so it is unit-tested without SwiftUI.
- **Views.** `LabListView` and `LabThreadView` replace `PerFileListView(config: .research)`. The
  Wishlist keeps `PerFileListView`. _Superseded 2026-11-30 when #812 merged: Wishlist became part of the Changes tab and `PerFileListView` and the whole `PerFileItems/` module were deleted (see P3-i)._

**Tech Stack:**
- Swift 6 and SwiftUI, macOS 15.7 deployment target;
- Swift Testing (`@Test`, `#expect`) in the `ScoutTests` target;
- the app's `ProcessRunner`, `GitServiceProtocol.commitPaths`, `FileSnapshot`/`VaultChange`/
  `VaultUndoController`, `FileSystemEventSource`, `CommentAuthor`, `InlineMarkdownText`;
- on the engine side, Python 3.12, typer and pytest for Task 1.

**Spec:** `docs/superpowers/specs/2026-11-21-research-lab-design.md`. Read §2 (the anti-goals),
§5, §6.1–6.4, §8, §9, §11 and §14a. The engine interfaces are in Plan 1
(`docs/superpowers/plans/2026-11-21-lab-plan-1-format-and-tools.md`) and Plan 2
(`docs/superpowers/plans/2026-11-22-lab-plan-2-research-brain.md`). `plugin/engine/scout/lab/cli.py`
and `summary.py` are the source of truth for verbs and JSON.

## Global Constraints

- **Branch.**
  - Worktree `~/.scout-worktrees/lab-plan-3`, branch `feat/lab-plan-3`, cut from `feat/lab-plan-2`
    (draft PR Raven-Scout/Scout#831), because the app calls Plan 2's `experiment stop` and reads
    its `running_detail`.
  - The PR is a draft with base `feat/lab-plan-2`. It is retargeted to `main` once #831 merges.
    Plans 2–4 merge together (ruling P2-c).
- **Session rules.**
  - Never run `release-app.sh`, `release-plugin.sh` or any release script.
  - Never use `--no-verify`. `.env*` files only through `envtool`.
  - Never push, merge or open a PR (the controller does).
  - Run affected tests only: one Swift suite at a time with `-only-testing:ScoutTests/<Suite>`,
    and the named pytest files. Never the whole suite locally.
  - Never run anything against `~/Scout`. Use temp-dir fixture vaults only.
- **Engine commands** run from `plugin/engine` with
  `PYTHONPATH=<absolute path to plugin/engine>` and the venv `plugin/engine/.venv`. If that venv
  is missing, make it with `uv venv` and `uv pip install -e '.[dev]'`.
- **App test command.** Run from `apps/macos`:
  `xcodebuild test -project Scout.xcodeproj -scheme Scout -destination 'platform=macOS' -only-testing:ScoutTests/<Suite> CODE_SIGNING_ALLOWED=NO CODE_SIGNING_REQUIRED=NO CODE_SIGN_IDENTITY=""`.
  The project uses synchronized folder groups, so a new file under `Scout/Lab/` or `ScoutTests/Lab/`
  joins its target without editing `project.pbxproj`. Check that once in Task 2; if it doesn't,
  add the files to the target.
- **Fixtures.**
  - Fixtures are anonymized: people Alex, Priya and Sam; comment author `alex`; no vault content.
  - Contract fixtures are never hand-edited. Regenerate them with
    `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_lab_contract.py` and
    `cp` them byte for byte into `apps/macos/ScoutTests/Fixtures/`.
- **Copy.**
  - Plain words, sentence case.
  - The owner's verbs are exactly *Approve, Reject, Pause, Resume, Close, Reopen, Veto, Stop,
    Comment*. Edit opens the KB editor.
  - There is never a Start, Done or "Run now" control (spec §2 anti-goal).
  - The tab title is **Lab**, and its subtitle is **Scout's research**.
- **Design system.** Use the `DS` components (`DS.font`, `DSChip`, `DSBanner`, `.buttonStyle(.ds(...))`,
  `EditorialActionButton`, `ProblemView`). `ButtonStyleGuardTests` and `CardStyleGuardTests` must
  keep passing. Visual details are decided in the running app, not from mockups (spec §14).
- **Accessibility.**
  - The sidebar row's identifier is `sidebar-lab`.
  - Every button gets an accessibility label that includes its target, e.g. "Veto E2".
  - `AccessibilityFoundationTests` must keep passing.
- **Writes.**
  - Every lab write runs `scoutctl lab <verb> … --author <handle>`. The app never writes a lab
    file itself, except when Undo restores the bytes captured around one of its own writes.
  - Each write is one commit, with the message `lab: <verb> <slug>[ <target>]`.
- **Changelog fragments.** For the app: `apps/macos/changelog.d/lab-plan-3.added.md` and
  `apps/macos/changelog.d/lab-plan-3.removed.md`. For the engine: `plugin/changelog.d/lab-plan-3.changed.md`.
  Use `- ` bullets with no headings. Never edit a CHANGELOG.md.

## Rulings made while planning (flag for review)

| Ruling | Decision | Cost if wrong |
|---|---|---|
| **P3-a** | The branch is cut from `feat/lab-plan-2` and the PR is stacked on #831. | It needs a retarget once #831 merges. |
| **P3-b** | The engine adds `proposes_close` to each `lab list` row. Without it the app can't tell which thread belongs under "Needs you" for a close-proposal. The field is additive, so `schema_version` stays 1. | One contract regeneration. |
| **P3-c** | Undo restores the bytes captured around the write (`VaultChange`) for every verb that writes vault files. It doesn't use the engine's inverse verbs. This is one path, the one per-file writes use, and the stale guard refuses an undo when a run changed the file in between. **Veto and Stop are not undoable:** the veto also lives in the owner's stores, which a restore can't take back, and a stop kills a process. Both ask for confirmation first. | Undoing a pause leaves no `resume` timeline entry. Git history keeps the record. |
| **P3-d** | "Seen" for the 💬 marker and the badge is the newest Scout reply stamp the owner has seen per thread, stored in `UserDefaults` under `labSeenReplies` (`[slug: "YYYY-MM-DD HH:MM"]`). Stamps compare as strings, since the engine writes them in one format and one zone. Opening a thread marks it seen. | Seen state doesn't sync across Macs. |
| **P3-e** | Understanding, question and timeline text render with `InlineMarkdownText`, so wikilinks open the KB tab. An experiment note, Evidence and **Edit** open in the KB tab's reader and editor (`AppState.requestOpenKBNote`). The full `KBReaderWebView` is editable and binding-based, so it isn't embedded. | The thread page doesn't show an experiment note's full body inline. |
| **P3-f** | The Lab's comment composer and list are new views (`LabCommentComposer`, `LabCommentList`). They reuse `CommentDraftState`, `CommentTextEditor` and `CommentAuthor`. `CommentComposerView` and `CommentListView` are typed to `ActionTask`/`TaskComment` and stay untouched. | Two small views rather than a shared generic one. |
| **P3-g** | A thread is listed under **Needs you** when it is proposed, Scout proposes closing it, or it has a planned experiment not yet past `not_before` (`planned` minus `due`). Otherwise it is listed under its status. Each thread appears once. | — |
| **P3-h** | Badge = `needs_you.proposals + needs_you.close_proposals + unseen Scout replies`, summed over threads. Unanswered owner comments are left out, because they are Scout's to act on (spec §8). | — |
| **P3-j** | The thread header shows the status and the last run, but not §8's "9 runs". Neither JSON document counts runs, and counting timeline entries would also count owner entries. | A smaller header. A `runs` count can be added to `lab show` later. |
| **P3-i** | The Research tab, `PerFileTabConfig.research`, the `researchQueuePath` setting and `AppState.researchDocumentService` are removed. The Lab takes Go-menu key ⌘7 (Changes ⌘6, Knowledge Base ⌘8). The KB's `research-queue` tile and entity group stay until Plan 4. _Changed 2026-11-30 when the Changes tab (Raven-Scout/Scout#812) merged: it replaced Proposals and Wishlist with one Changes row, so the Lab moved from key `8` to ⌘7 and the KB from `9` to ⌘8. With Wishlist gone too, nothing used PerFileItems any more: it was deleted, with the Settings "Folders" section and the `wishlistPath` / `researchQueuePath` keys._ | Plan 4 must clean those up. |

## Review Focus

1. **An engine without `scoutctl lab`** (an older engine, or one still updating) shows "The Lab
   needs a newer Scout engine". It never shows an empty lab, an error dump or a crash. Tested in
   Task 3.
2. **A thread that doesn't match the lab format.** A list row with `error` set, or a thread with
   `problems`, still lists and opens. Its page says "This thread doesn't match the lab format",
   names each problem's line, and offers **Open in Knowledge Base**. The owner verbs stay usable.
   Tested in Tasks 4 and 7.
3. **A research run writes the thread while the owner acts.**
   - A verb refused by the engine (lock timeout, a status that changed) shows the engine's
     message and leaves the files alone.
   - An undo after a run changed the same file is refused as stale and overwrites nothing.

   Tested in Task 5.
4. **A thread that disappears while its page is open** (rejected and cleaned up, renamed, or
   made private). The page shows "This thread is gone" with a way back to the list. It never
   crashes and never shows stale actions. Tested in Task 7.
5. **A vault with no `knowledge-base/lab/`** shows the empty state ("No research threads yet.
   Scout proposes some in its next research run."). When the folder appears, the list fills in
   without a relaunch. Tested in Task 3.

---

### Task 1: Engine: `proposes_close` on each list row

**Files:**
- Modify: `plugin/engine/scout/lab/summary.py` (`_summary`, `_broken_summary`)
- Modify: `plugin/engine/tests/unit/test_lab_summary.py`, or the existing `lab list` unit test file
- Regenerate: `plugin/engine/tests/fixtures/contract/lab-list.json` and `lab-list-detached.json`
- Create: `plugin/changelog.d/lab-plan-3.changed.md`

**Interfaces:**
- Produces: every `lab list --json` row carries `"proposes_close": bool`. It is the existing
  `_proposes_close(thread)`, and false in `_broken_summary`. `schema_version` stays 1.

- [ ] **Step 1: Write the failing test.** Add `test_list_row_says_when_scout_proposes_closing`.
  On the fixture thread, after `ops.propose_close(vault, "summary-drift", "nothing left to ask")`,
  assert `lab_list(...)["threads"][0]["proposes_close"] is True`. On a fresh copy, assert it is
  `False`. Add one assertion that a broken row has `"proposes_close": False`.
- [ ] **Step 2: Run it; it fails** with `KeyError: 'proposes_close'`.
- [ ] **Step 3: Add the key** to `_summary` and `_broken_summary`.
- [ ] **Step 4: Regenerate the contract fixtures and run the tests.** Run
  `env SCOUT_REGEN_CONTRACT=1 .venv/bin/python -m pytest tests/unit/test_lab_contract.py`, then
  run that file again without the variable, plus the summary test. Both pass. The fixture diff
  adds only `proposes_close` lines.
- [ ] **Step 5: Changelog and gates.**
  - The fragment bullet is `- \`scoutctl lab list --json\` says, for each thread, whether Scout proposes closing it.`
  - Then `ruff check`, `ruff format --check` and `mypy scout/lab` pass.
- [ ] **Step 6: Commit** `feat(lab): lab list rows say whether Scout proposes closing them`.

### Task 2: Swift contract types and fixture copies

**Files:**
- Create: `apps/macos/Scout/Lab/Models/LabDocuments.swift`
- Create: `apps/macos/ScoutTests/Lab/LabContractTests.swift`
- Copy: `plugin/engine/tests/fixtures/contract/{lab-list,lab-list-detached,lab-thread}.json` →
  `apps/macos/ScoutTests/Fixtures/`
- Modify: `.github/workflows/contract.yml`, with one byte-compare step per file, in the same shape
  as the "Parser corpus is byte-identical across clients" step: glob
  `apps/*/[Ss]cout*Tests/Fixtures/<name>`, plus the `git ls-files` discovery check.

**Interfaces:**
- Produces (all `nonisolated struct …: Decodable, Equatable, Sendable`, snake_case `CodingKeys`):
  - `LabListDocument { schemaVersion: Int; threads: [LabThreadSummary]; needsYou: LabNeedsYou }`
  - `LabNeedsYou { proposals: Int; closeProposals: Int }`
  - `LabThreadSummary`:
    - `slug, path, title, question, status: String`, `visibility: String`;
    - `counts: LabCounts`, `unansweredComments: Int`, `scoutReplies: [LabReplyRef]`;
    - `experiments: LabExperimentIDs`, `lastRun: String?`, `problems: Int`, `checkpointBytes: Int`;
    - `proposesClose: Bool`, `error: String?`.
  - `LabCounts { open, answered, dropped, raised7d: Int }`. The key `raised_7d` maps to
    `raised7d`.
  - `LabReplyRef { target: String; stamp: String }`
  - `LabExperimentIDs { planned, running, due, held: [String]; runningDetail: [LabRunningDetail] }`
  - `LabRunningDetail { eid: String; detached: Bool; elapsed: String?; deadline: String?; finished: Bool? }`
  - `LabThreadDocument`:
    - `schemaVersion: Int`, `slug, path, title, status, visibility, question, understanding: String`;
    - `open, answered: [LabQuestion]`, `experiments: [LabExperiment]`, `privateExperiments: Int`;
    - `evidence: [LabEvidence]`, `comments: [LabComment]`, `unansweredComments: Int`;
    - `timeline: [LabTimelineEntry]`, `problems: [LabProblem]`.

    Thread-level `frontmatter` isn't decoded.
  - `LabQuestion { qid, text, status, when: String; note: String?; line: Int; comments: [LabComment] }`
  - `LabComment { author: String; text: String; stamp: String?; line: Int; replies: [LabComment]; var isScout: Bool { author == "scout" } }`
  - `LabExperiment { eid, target, title, status, when: String; note: String?; line: Int; comments: [LabComment]; frontmatter: LabExperimentFrontmatter? }`
  - `LabExperimentFrontmatter { notBefore: String?; costCapUsd: Double?; questions: [String]?; timeoutHours: Double?; models: [LabModelRef]? }`.
    Every field is optional, and unknown keys are ignored.
  - `LabModelRef { repo: String; revision: String }`
  - `LabEvidence { target: String; why: String; line: Int }`, `LabProblem { line: Int; message: String }`
  - `LabTimelineEntry { stamp: String; tag: String; bullets: [String] }`
  - `enum LabDecode { static let supportedSchemaVersion = 1; static func list(_ data: Data) throws -> LabListDocument; static func thread(_ data: Data) throws -> LabThreadDocument }`.
    It throws `LabDecodeError.unsupportedSchema(Int)` when `schema_version` isn't 1.

  Check the exact key spellings and the nullable fields (`note`, `stamp`, `last_run`, `error`)
  against the three fixtures, not against this list. Where they differ, the fixtures win.

- [ ] **Step 1: Copy the fixtures** with `cp` and confirm `cmp` reports nothing.
- [ ] **Step 2: Write the failing tests** in `LabContractTests` (`@Suite("Lab contract")`):
  - `listFixtureDecodes`:
    - `threads.count`, the first row's `slug == "summary-drift"`, and its `counts`;
    - `needsYou`;
    - `proposesClose == false`;
    - the first `scoutReplies` stamp.

    The values come from `lab-list.json`.
  - `detachedFixtureDecodesRunningDetail`: one `runningDetail` entry with `detached == true`,
    `elapsed`, `deadline` and `finished`, as in `lab-list-detached.json`.
  - `threadFixtureDecodes`:
    - the open and answered QIDs;
    - `answered[1].status == "dropped"`;
    - the first comment's author `alex`, with one Scout reply whose `isScout` is true;
    - the experiment E2's `frontmatter.notBefore == "2026-11-21T13:00"` and `costCapUsd == 1.0`;
    - the timeline count and the first entry's tag;
    - `problems.isEmpty`.
  - `unknownSchemaIsRefused`: a copy of the list fixture with `schema_version` 2 throws
    `LabDecodeError.unsupportedSchema(2)`.
  - `unknownKeysAreIgnored`: the list fixture with an extra key in a row still decodes.
- [ ] **Step 3: Run the suite** (`-only-testing:ScoutTests/LabContractTests`). It fails because
  the types don't exist.
- [ ] **Step 4: Implement `LabDocuments.swift`.**
- [ ] **Step 5: Run the suite again.** It passes. Then run the three `cmp` checks from the new
  contract.yml steps locally; each prints `OK`.
- [ ] **Step 6: Commit** `feat(app): Lab contract types and fixture copies`.

### Task 3: `LabService`: the read store

**Files:**
- Create: `apps/macos/Scout/Lab/LabService.swift`
- Create: `apps/macos/ScoutTests/Lab/LabServiceTests.swift`

**Interfaces:**
- Consumes: Task 2's `LabDecode` and types; `ProcessRunner`; `FileSystemEventSource`.
- Produces:
  - `@MainActor final class LabService: ObservableObject`:
    - `init(scoutctl: @escaping () -> URL?, argumentsPrefix: [String], runner: any ProcessRunner, vault: URL, fileEvents: any FileSystemEventSource)`.
      The closure returns nil while the engine is gated, as `RunProtectionService` does.
    - `@Published private(set) var list: LabListDocument?`. The last good list is kept on error.
    - `@Published private(set) var availability: LabAvailability`
    - `@Published private(set) var revision: Int`. It goes up by one each time a read returns a
      list different from the last one, so an open thread page knows to reload.
    - `func refresh() async`. Concurrent calls coalesce into one in-flight read plus at most one
      more, the `inFlight`/`readAgain` pattern of `ScoutUsageService`.
    - `func thread(_ slug: String) async throws -> LabThreadDocument`
    - `func start()`: watch for changes and do a first `refresh()`.
  - `enum LabAvailability: Equatable { case loading, ready, engineTooOld, engineUnavailable, failed(String) }`
  - `enum LabServiceError: Error, Equatable { case engineTooOld, engineUnavailable, noSuchThread(String), failed(String) }`
  - `static let listArguments = ["lab", "list", "--json"]` and
    `static func showArguments(_ slug: String) -> [String]`, which returns `["lab", "show", slug, "--json"]`.
  - `nonisolated static func failure(exitCode: Int32, stderr: String) -> LabServiceError`:
    - exit 2 with `No such command` in stderr → `.engineTooOld`;
    - stderr containing `no lab thread '` → `.noSuchThread(slug)`;
    - anything else → `.failed(<the last non-empty stderr line>)`.

**Watching:** watch `<vault>/knowledge-base/`. React only to events whose path is under
`knowledge-base/lab/`, so the store hears the folder being created. Debounce 250 ms. This
follows `PerFileDocumentService.startWatching` _(2026-11-30: that service was deleted in #812; follow `ActionItemsDocumentService` instead)_.

- [ ] **Step 1: Write the failing tests.** Use a stub runner, like `StubUsageRunner` in
  `ScoutUsageServiceTests`, and a fake event source, like the one the `PerFileDocumentServiceTests`
  suite used _(2026-11-30: deleted in #812; see `ActionItemsDocumentServiceTests`)_.
  - `refreshDecodesTheList`: the runner returns the `lab-list.json` fixture. Expect
    `availability == .ready`, `list?.threads.count` as in the fixture, and the recorded arguments
    `prefix + ["lab","list","--json"]`.
  - `oldEngineIsEngineTooOld` (Review Focus 1): exit 2 with stderr
    `Usage: scoutctl … Error: No such command 'lab'.` Expect `availability == .engineTooOld` and
    `list == nil`.
  - `gatedEngineIsUnavailable`: the closure returns nil. Expect `.engineUnavailable` and that no
    process ran.
  - `aFailureKeepsTheLastList`: one good read, then exit 1 with stderr `Error: lab lock busy`.
    Expect `list` unchanged and `availability == .failed("Error: lab lock busy")`.
  - `noLabFolderIsAnEmptyReadyList` (Review Focus 5): the runner returns
    `{"schema_version":1,"threads":[],"needs_you":{"proposals":0,"close_proposals":0}}`. Expect
    `.ready` and zero threads.
  - `aLabFolderAppearingTriggersARefresh` (Review Focus 5): the fake source emits an event for
    `<vault>/knowledge-base/lab/lab.md`. Expect a second runner call. An event for
    `<vault>/knowledge-base/people/alex.md` causes none.
  - `showMapsAMissingThread`: exit 1 with stderr `Error: no lab thread 'gone'`. Expect `thread("gone")`
    to throw `.noSuchThread("gone")`.
  - `concurrentRefreshesCoalesce`: three overlapping `refresh()` calls on a gated runner lead to at
    most two runs.
- [ ] **Step 2: Run the suite; it fails.**
- [ ] **Step 3: Implement `LabService`.**
- [ ] **Step 4: Run the suite; it passes.**
- [ ] **Step 5: Commit** `feat(app): LabService reads the lab through scoutctl`.

### Task 4: `LabListModel`: groups, rows, markers and the badge

**Files:**
- Create: `apps/macos/Scout/Lab/Models/LabListModel.swift`
- Create: `apps/macos/Scout/Lab/LabSeenStore.swift`
- Create: `apps/macos/ScoutTests/Lab/LabListModelTests.swift`

**Interfaces:**
- Consumes: `LabListDocument`, `LabThreadSummary`.
- Produces:
  - `nonisolated struct LabSeenStore` with:
    - `init(defaults: UserDefaults)`;
    - `static let key = "labSeenReplies"`;
    - `func newestSeen(_ slug: String) -> String?`;
    - `func markSeen(_ slug: String, newest: String?)`, a no-op for nil.
  - `enum LabGroup: CaseIterable { case needsYou, active, paused, closedAndRejected }`, with
    `var title: String`: "Needs you", "Active", "Paused", "Closed and rejected".
  - `nonisolated struct LabRow: Identifiable, Equatable`:
    - `id` (the slug), `title`, `question`;
    - `progress: String`;
    - `lastRun: String?`;
    - `hasExperiment: Bool` (⚗: planned or running is non-empty);
    - `unseenReplies: Int` (💬 shows when it is above 0);
    - `needsYouReason: String?`: "Proposed", "Scout proposes closing it", or "Experiment
      planned"; nil outside Needs you;
    - `isBroken: Bool` (`error != nil || problems > 0`).
  - `enum LabListModel` with:
    - `static func groups(_ list: LabListDocument, seen: LabSeenStore) -> [(LabGroup, [LabRow])]`.
      It returns non-empty groups only, in `LabGroup` order, each keeping the engine's row order.
    - `static func badge(_ list: LabListDocument?, seen: LabSeenStore) -> Int`, per ruling P3-h.
    - `static func progress(_ counts: LabCounts) -> String`
    - `static func unseen(_ row: LabThreadSummary, seen: LabSeenStore) -> Int`: the count of
      `scoutReplies` whose stamp is newer than `newestSeen(slug)`, or all of them when nothing is
      stored.

**Progress text, exactly:** `"<open> of <open+answered+dropped> open"`, plus
`" · <raised7d> raised this week"` when `raised7d > 0`. For example "3 of 7 open · 1 raised this
week". With no questions at all, it is "No questions yet".

- [ ] **Step 1: Write the failing tests.** Build each document from the `lab-list.json` fixture,
  adjusting values in code with `var` copies, never by editing the fixture.
  - `proposedThreadIsNeedsYou`: status `proposed` → `.needsYou`, reason "Proposed".
  - `closeProposalIsNeedsYou`: active with `proposesClose` → `.needsYou`, reason "Scout proposes closing it".
  - `plannedNotDueIsNeedsYou`: active with planned `["E2"]` and due `[]` → `.needsYou`, reason
    "Experiment planned". With due `["E2"]` it stays `.active`.
  - `closedAndRejectedShareAGroup`: both statuses → `.closedAndRejected`.
  - `eachThreadAppearsOnce`: a proposed thread that also proposes closing appears once, with
    reason "Proposed".
  - `progressText`:
    - counts (3, 3, 1, 1) → "3 of 7 open · 1 raised this week";
    - counts (2, 0, 0, 0) → "2 of 2 open";
    - counts all 0 → "No questions yet".
  - `unseenCountsRepliesNewerThanSeen`: replies `2026-11-21 01:11` and `2026-11-20 09:00` with
    seen `2026-11-20 09:00` → 1. With nothing stored → 2. After
    `markSeen(slug, newest: "2026-11-21 01:11")` → 0.
  - `badgeSumsProposalsCloseProposalsAndUnseen`: `needs_you` (1, 1) plus 2 unseen replies → 4.
    A nil list → 0.
  - `brokenRowIsKept` (Review Focus 2): a row with `error` set is listed under its status with
    `isBroken == true`.
- [ ] **Step 2: Run the suite; it fails.**
- [ ] **Step 3: Implement.** `LabSeenStore` uses an in-memory `UserDefaults(suiteName:)` in tests.
- [ ] **Step 4: Run the suite; it passes.**
- [ ] **Step 5: Commit** `feat(app): Lab list groups, row text and badge`.

### Task 5: `LabWriter`: owner verbs, commits and undo

**Files:**
- Create: `apps/macos/Scout/Lab/LabWriter.swift`
- Modify: `apps/macos/Scout/Services/VaultWrite.swift`: add `UndoUnavailable.ownerRecord` with doc
  comment "The write also changed a record outside the vault (a veto, a stop), which undo can't
  take back."
- Modify: wherever `UndoUnavailable` is switched over for copy (find with `grep -rn "multiLineText" Scout`).
  `.ownerRecord` reads "A veto or a stop can't be undone. If the work is still wanted, Scout can
  plan a new experiment."
- Modify: `apps/macos/Scout/Services/WriteProblem.swift`: map `LabWriterError` to a problem.
- Create: `apps/macos/ScoutTests/Lab/LabWriterTests.swift`

**Interfaces:**
- Consumes: `ProcessRunner`, `GitServiceProtocol.commitPaths`, `FileSnapshot`, `VaultChange`,
  `UndoUnavailable`, `CommentAuthor`.
- Produces:
  - `enum LabCommentTarget: Equatable, Sendable { case thread; case question(String); case experiment(String) }`,
    with `var flag: String`: "thread", the QID, or the EID.
  - `enum LabOp: Equatable, Sendable`:
    - `case approve(slug: String), reject(slug: String, reason: String?), pause(slug: String),
      resume(slug: String), close(slug: String, reason: String?), reopen(slug: String)`;
    - `case comment(slug: String, on: LabCommentTarget, text: String)`;
    - `case veto(slug: String, eid: String)`, `stop(slug: String, eid: String)`.

    It also has `var slug: String`, `var verb: String` (the scoutctl verb word, with "stop" for
    `stop`), `var actionName: String` for the Undo menu ("Approve Thread", "Comment", "Pause
    Thread", …), and `var isUndoable: Bool` (false for veto and stop).
  - `nonisolated static func arguments(for op: LabOp, author: String) -> [String]`:
    - approve → `["lab","approve",slug,"--author",author]`; the other status verbs are the same
      shape, with `"--reason", r` appended when a reason is given;
    - comment → `["lab","comment",slug,"--on",on.flag,"--author",author,"--text",text]`;
    - veto → `["lab","veto",slug,eid,"--author",author]`;
    - stop → `["lab","experiment","stop",slug,eid,"--author",author]`.
  - `nonisolated static func authorHandle(_ configuredName: String) throws -> String`: wraps
    `CommentAuthor.handle`, and throws `LabWriterError.reservedAuthor` when the handle is "scout"
    in any case.
  - `struct LabWriteResult: Sendable { let change: VaultChange?; let undoUnavailable: UndoUnavailable?; let note: String? }`.
    `note` carries a stop's pending line (`runs.STOP_PENDING`) when stderr has it.
  - `enum LabWriterError: Error, Equatable { case reservedAuthor, cliNonZeroExit(exitCode: Int32, message: String), processFailed(String) }`.
    `message` is the engine's last non-empty stderr line with the `Error: ` prefix removed.
  - `actor LabWriter`:
    - `init(scoutctl: @escaping @Sendable () -> URL?, argumentsPrefix: [String], vault: URL, runner: any ProcessRunner, git: (any GitServiceProtocol)?, authorName: @escaping @Sendable () -> String)`.
    - `func submit(_ op: LabOp) async throws -> LabWriteResult`. Writes are serialised through a
      `tail` task chain, like `ActionItemsWriter`.
    - `func restore(_ change: VaultChange, _ direction: UndoDirection) async throws`: delegates to
      `change.apply(direction, git: git, repo: vault)`.

**What a write snapshots (the candidate set):** `knowledge-base/lab/lab.md`, every `*.md` directly
in `knowledge-base/lab/<slug>/` (the front page, the timeline and its shards), and every `*.md`
directly in `knowledge-base/lab/<slug>/experiments/`. The set is captured before and after the
call. `VaultChange(actionName:before:after:)` keeps the files that changed. The commit takes
exactly those vault-relative paths. Experiment folders are never snapshotted or committed, since
they hold a running experiment's outputs.

- [ ] **Step 1: Write the failing tests.** Use a temp vault holding a copy of
  `plugin/engine/tests/fixtures/lab/summary-drift/` and a recording runner that writes the file
  change a real verb would make, by appending a line to the front page and the timeline. Add a fake
  `GitServiceProtocol` that records `commitPaths` calls.
  - `argumentsForEveryVerb`: one `#expect` per `LabOp` case, against the exact arrays above.
  - `scoutIsAReservedAuthor`: `authorHandle("Scout")` and `authorHandle("scout")` throw
    `.reservedAuthor`. `authorHandle("Alex Smith")` returns `CommentAuthor.handle("Alex Smith")`.
  - `aVerbCommitsOnlyTheFilesItChanged`: approve → one `commitPaths` call with the front page and
    timeline paths, message `"lab: approve summary-drift"`. Nothing under `experiments/<…>/` is
    included even when an untracked output file exists there.
  - `aCommentCommitsWithItsTarget`: comment on Q3 → message `"lab: comment summary-drift Q3"`.
  - `aRefusedVerbChangesNothing` (Review Focus 3): exit 1 with stderr
    `Error: cannot pause a closed thread`. Expect it to throw
    `.cliNonZeroExit(exitCode: 1, message: "cannot pause a closed thread")`, with no commit and
    the files unchanged.
  - `undoRestoresTheBytes`: approve, then `restore(change, .undo)` → the front page bytes equal the
    snapshot taken before.
  - `undoAfterARunEditIsStale` (Review Focus 3): approve, then append a line to the timeline
    outside the writer (the run), then `restore(change, .undo)` → it throws
    `VaultWriteError.undoStale`, and the timeline still holds the run's line.
  - `vetoAndStopAreNotUndoable`: the result has `change == nil` and
    `undoUnavailable == .ownerRecord`. Veto still commits its changed files.
  - `stopPendingIsPassedOn`: stop with exit 0 and stderr
    `the stop is pending: the supervisor will stop at its next check` →
    `note == "the stop is pending: the supervisor will stop at its next check"`.
  - `writesAreSerialised`: two concurrent submits run their processes one after the other.
- [ ] **Step 2: Run the suite; it fails.**
- [ ] **Step 3: Implement.** Map `LabWriterError` in `WriteProblem.from(_:action:)`:
  - `.reservedAuthor` reads "Your comment name is 'scout', which is Scout's own. Set another
    name in Settings ▸ Authorship." (link it like `CommentComposerView` does).
  - `.cliNonZeroExit` shows `message` as the problem text.
- [ ] **Step 4: Run the suite, plus `VaultUndoControllerTests` and `WriteProblemTests`** (if that
  suite exists) to show the new `UndoUnavailable` case didn't break them.
- [ ] **Step 5: Commit** `feat(app): LabWriter runs owner verbs through scoutctl, commits and undoes`.

### Task 6: The Lab tab replaces Research: sidebar, list and wiring

**Files:**
- Modify: `apps/macos/Scout/Shell/MainWindowView.swift`:
  - `SidebarItem`: replace `.research` with `.lab` in the same position;
  - `statusLabel`;
  - the badge argument;
  - the `detail` route.
- Modify: `apps/macos/Scout/Shell/GoCommands.swift`:
  - `.lab` → title "Lab", `systemImage` "flask", `goShortcutKey` "7" (was "8" before #812 merged; see P3-i);
  - `accessibilityIdentifier` "sidebar-lab";
  - `badgeDescription` `"\(count) for you"`. _Corrected 2026-11-30: the code says `"N need(s) you"`, shared with Sessions and Changes (`SidebarItem.badgeDescription`)._
- Modify: `apps/macos/Scout/Shell/SidebarView.swift`: `labBadge: Int` replaces `researchBadge`.
- Modify: `apps/macos/Scout/Shell/AppState.swift`:
  - remove `researchDocumentService` and everything that feeds it;
  - add `let labService: LabService`, `let labWriter: LabWriter`,
    `let labSeen: LabSeenStore`, `@Published private(set) var labBadge: Int`;
  - recompute `labBadge` when `labService.list` changes or a thread is marked seen. Use the
    `@Published` Int pattern of `sessionsNeedsYouCount`, not an `objectWillChange` forward;
  - add `func markLabSeen(_ slug: String, newest: String?)`. It updates `labSeen` and recomputes
    `labBadge`, and is the only way a view marks a thread seen;
  - `labService.start()` goes inside the `startsBackgroundWork` guard.
- Modify: `apps/macos/Scout/Shell/SettingsView.swift`: remove the "Research queue folder" field
  and its `@AppStorage("researchQueuePath")`.
- Modify: `apps/macos/Scout/PerFileItems/PerFileTabConfig.swift`: remove `static let research`. _Superseded 2026-11-30 when #812 merged: `PerFileTabConfig` was deleted with the module, so there is nothing to edit (see P3-i)._
- Create: `apps/macos/Scout/Lab/Views/LabListView.swift`
- Modify the tests that name the Research tab:
  - `ScoutTests/Shell/PageLayoutTests.swift` (the `.lab` case renders `LabListView`);
  - `ScoutTests/Shell/ComponentSmokeTests.swift` (wishlist only);
  - `ScoutTests/PerFile/PerFileTabConfigTests.swift` (drop the research config test); _superseded 2026-11-30 when #812 merged: deleted, skip this_
  - `ScoutTests/Shell/ViewSmokeTests.swift` (no research-queue dir);
  - any sidebar or Go-key test that lists items.

  Leave `ItemActivityTests`' `.family(.research)` alone: that is the run type, not the tab.
- Create: `apps/macos/ScoutTests/Lab/LabListViewTests.swift`

**Interfaces:**
- Consumes: Tasks 3–5.
- Produces:
  - `struct LabListView: View`. It reads `@EnvironmentObject var lab: LabService` and
    `@EnvironmentObject var appState: AppState` (for `labSeen`, `labWriter` and
    `requestOpenKBNote`). It holds `@State var selection: String?` (the slug) and renders the
    page in a split: list on the left, `LabThreadView(slug:)` (Task 7) on the right, or a
    placeholder while nothing is selected.
  - `enum LabListCopy` holds the static strings, exactly:
    - `subtitle` = "Scout's research";
    - `empty` = "No research threads yet. Scout proposes some in its next research run.";
    - `engineTooOld` = "The Lab needs a newer Scout engine. Update Scout to see research threads.";
    - `engineUnavailable` = "The Lab appears once the Scout engine is ready.";
    - `failed(_ m: String)` = "Couldn't read the lab: \(m)".

**The list:**
- Groups come from `LabListModel.groups`. **Closed and rejected** starts collapsed.
- Each row shows:
  - the title, and the question on one line, truncated;
  - the progress text and the last run date;
  - ⚗ when `hasExperiment`;
  - 💬 with the count when `unseenReplies > 0`;
  - `needsYouReason` as a `DSChip` inside Needs you;
  - a "doesn't match the lab format" chip when `isBroken`.
- The route injects `.environment(\.openKBNote, StableAction { [appState] in appState.requestOpenKBNote($0) })`,
  as the Action Items route does.

- [ ] **Step 1: Write the failing tests.**
  - `LabListViewTests.copyIsPlain`: assert the `LabListCopy` strings exactly as listed above.
  - `LabListViewTests.rendersEachAvailability`: build `LabListView` with a `LabService` driven by a
    stub runner into `.ready` (fixture), `.ready` (empty), `.engineTooOld` and `.failed`. Render
    each the way `PageLayoutTests` renders a page, and assert it doesn't crash.
  - `PageLayoutTests`: add the `.lab` case.
  - A sidebar test asserting `SidebarItem.lab.title == "Lab"`, `accessibilityIdentifier == "sidebar-lab"`,
    `goShortcutKey == "7"` (was "8" before #812 merged; see P3-i) and `badgeDescription(3) == "3 for you"` _(2026-11-30: the real text is "3 need you")_, and that `SidebarItem` has
    no `research` case. The last part is a compile-level check: the test switch is exhaustive.
- [ ] **Step 2: Run** `LabListViewTests`, `PageLayoutTests`, `AccessibilityFoundationTests`,
  `ComponentSmokeTests`, `ViewSmokeTests` and `PerFileTabConfigTests`. The Lab ones fail. _(2026-11-30: `PerFileTabConfigTests` was deleted in #812; skip it.)_
- [ ] **Step 3: Implement the swap and `LabListView`.** Check that `flask` renders on macOS 15.7.
  If it doesn't, use `testtube.2` and say so in the report.
- [ ] **Step 4: Run the same suites, plus `ButtonStyleGuardTests` and `CardStyleGuardTests`.**
  All pass.
- [ ] **Step 5: Launch the app once** against a temp fixture vault: copy the fixture thread into
  `<tmp>/knowledge-base/lab/summary-drift/`, and point the app at it the way the app README
  describes for a test vault. Confirm the Lab row, its badge and the list. Take one screenshot
  for the report. Never point the app at `~/Scout`.
- [ ] **Step 6: Commit** `feat(app): the Lab tab replaces Research`.

### Task 7: The thread page (read)

**Files:**
- Create: `apps/macos/Scout/Lab/Views/LabThreadView.swift`
- Create: `apps/macos/Scout/Lab/Views/LabThreadSections.swift`: the question, experiment,
  timeline and evidence rows.
- Create: `apps/macos/Scout/Lab/Views/LabCommentList.swift`
- Create: `apps/macos/Scout/Lab/Models/LabThreadModel.swift`
- Create: `apps/macos/ScoutTests/Lab/LabThreadModelTests.swift`

**Interfaces:**
- Consumes: `LabService.thread(_:)`, `LabThreadDocument`, the matching `LabThreadSummary` (for
  `runningDetail`), `LabSeenStore`, `InlineMarkdownText`.
- Produces:
  - `struct LabThreadView: View { let slug: String }`. It loads with
    `.task(id: "\(slug)#\(lab.revision)")`, so it reloads when the list changes. On load it
    calls `appState.markLabSeen(slug, newest: LabThreadModel.newestReply(doc))`. Its states are loading,
    loaded, gone (Review Focus 4) and failed.
  - `enum LabThreadModel` with these functions:
    - `static func header(_ doc: LabThreadDocument, summary: LabThreadSummary?) -> String`:
      "Active · last Nov 21 01:11", with the status word capitalized. With no `lastRun` it is
      just the status.
    - `static func verbs(for status: String) -> [LabVerb]`. It gives `[.approve, .edit, .reject]`
      for proposed, `[.pause, .close]` for active, `[.resume, .close]` for paused, and `[.reopen]`
      for closed and rejected.
    - `static func experimentLine(_ e: LabExperiment, detail: LabRunningDetail?) -> String`:
      - planned → "planned, runs after Nov 21 13:00", from `frontmatter.notBefore`;
      - running and detached → "running, 2h10m of 12h00m", from `elapsed` and `deadline`;
      - running, detached and `finished == true` → "finished, waiting for the next research run";
      - done, abandoned or vetoed → the status word plus `when`, and ` — <note>` when a note exists.
    - `static func experimentActions(_ e: LabExperiment, threadStatus: String, detail: LabRunningDetail?) -> [LabVerb]`.
      It gives `.veto` when the experiment is planned or running and the thread is active or
      paused; `.stop` when it is running, `detail?.detached == true` and `detail?.finished != true`;
      `.open` always; and `.comment` always.
    - `static func timelineLine(_ t: LabTimelineEntry) -> String`: "<tag> — <first bullet>", with
      `**…:**` labels stripped.
    - `static func newestReply(_ doc: LabThreadDocument) -> String?`: the newest Scout reply
      stamp anywhere in the document. The view marks the thread seen with it on appear.
    - `static func goneMessage` = "This thread is gone. It may have been removed or made private."
    - `static func formatProblem` = "This thread doesn't match the lab format. Scout's lint names each line below."
  - `enum LabVerb: Equatable { case approve, edit, reject, pause, resume, close, reopen, veto, stop, open, comment }`,
    with `var title: String` (the capitalized word).

**Layout (spec §8; details decided in the running app):**
- the header and the verb buttons;
- Question;
- Understanding, rendered with `InlineMarkdownText`;
- **Open questions (n of m open)**: each row shows its QID, its text, ⚗ with the EID when an
  experiment targets it, 💬 with the reply count, and its comments;
- an **▸ Answered (a) · Dropped (d)** disclosure;
- **Experiments**: each line with its actions, plus "n private experiments not shown" when
  `privateExperiments > 0`;
- **Timeline**: newest first, the first 5 shown, then **▸ older**;
- **Evidence**: each entry opens `requestOpenKBNote(target)`;
- **Comments**: the thread-level list, via `LabCommentList`.

Problems show as a `DSBanner` with `formatProblem` above the sections, one line per problem
("line 12: …"), and an **Open in Knowledge Base** button that opens the front page
(`requestOpenKBNote(slug)`).

`LabCommentList(comments: [LabComment])` renders each comment's author and text, with its replies
indented. Scout replies get the same mark glyph `CommentListView` uses for Scout. The byline
format matches Action Items. An owner comment with no Scout reply shows
`LabThreadModel.waiting` = "Waiting for the next research run" under it. That keeps the spec's
"comments that vanish" anti-goal visible.

- [ ] **Step 1: Write the failing tests** in `LabThreadModelTests`, using the `lab-thread.json`
  fixture:
  - `headerText`: the fixture → "Active · last Nov 21 01:11", or whatever the fixture's
    `last_run` gives, written out in the test. A nil summary → "Active".
  - `verbsByStatus`: all five statuses, against the exact arrays above.
  - `experimentLines`:
    - E2 planned → "planned, runs after Nov 21 13:00";
    - a running detached detail (`2h10m`, `12h00m`, unfinished) → "running, 2h10m of 12h00m";
    - finished → "finished, waiting for the next research run";
    - a done one with a note → "done 2026-11-20 — <note>", from the fixture's E1.
  - `experimentActions`:
    - planned in an active thread → [.veto, .open, .comment];
    - running and detached, unfinished → [.veto, .stop, .open, .comment];
    - running and attached → [.veto, .open, .comment];
    - planned in a closed thread → [.open, .comment];
    - done → [.open, .comment].
  - `timelineLineStripsLabels`: the bullets `["**Did:** drafted E2", "**Found:** …"]` → "research run — drafted E2".
  - `newestReplyFindsNestedReplies`: it returns the fixture's newest `scout` stamp.
  - `goneAndProblemCopy`: the exact strings, `waiting` included.
  - `unansweredCommentIsWaiting`: add `static func isWaiting(_ c: LabComment) -> Bool`: true for
    a non-Scout comment with no Scout reply. It is false for the fixture's answered `alex`
    comment and true for an `alex` comment with no replies.
  - `aProblemThreadKeepsItsVerbs` (Review Focus 2): a document with one problem still returns
    `verbs(for: "active") == [.pause, .close]`.
- [ ] **Step 2: Run the suite; it fails.**
- [ ] **Step 3: Implement the model and the views.** `LabThreadView` maps
  `LabServiceError.noSuchThread` to the gone state, with a **Back to the list** button that
  clears the selection (Review Focus 4). The verb buttons are visible here, but they are inert
  until Task 8 wires them.
- [ ] **Step 4: Run the suite, plus a render smoke test** that renders `LabThreadView` for the
  fixture, gone and failed states inside `LabListViewTests`. All pass.
- [ ] **Step 5: Commit** `feat(app): the Lab thread page`.

### Task 8: The thread page (write): verbs, comments, veto, stop, undo

**Files:**
- Create: `apps/macos/Scout/Lab/Views/LabCommentComposer.swift`
- Modify: `apps/macos/Scout/Lab/Views/LabThreadView.swift` and `LabThreadSections.swift`
- Create: `apps/macos/Scout/Lab/LabActions.swift`
- Create: `apps/macos/ScoutTests/Lab/LabActionsTests.swift`

**Interfaces:**
- Consumes: `LabWriter.submit`, `LabOp`, `LabVerb`, `VaultUndoController`, `UndoStep.restoring`,
  `WriteProblem.from`, `CommentDraftState`, `CommentTextEditor`.
- Produces:
  - `@MainActor struct LabActions` with:
    - `init(writer: LabWriter, service: LabService, undo: VaultUndoController)`;
    - `func perform(_ op: LabOp, undoManager: UndoManager?) async -> Bool`. It submits, then
      `await service.refresh()`, then registers `UndoStep.restoring(change) { try await writer.restore($0, $1) }`
      with refresh `{ await service.refresh() }` when `change != nil`, or
      `undo.noteNotUndoable(op.actionName, .ownerRecord)` when not undoable. On a thrown error it
      sets `undo.problem = WriteProblem.from(error, action: op.actionName.lowercased())` and
      returns false. It returns true on success.
    - `static func op(for verb: LabVerb, slug: String, eid: String?) -> LabOp?`, for the verbs
      that need no text. `.edit`, `.open` and `.comment` are nil.
    - `static func confirmation(for op: LabOp) -> (title: String, message: String, button: String)?`:
      - veto → ("Veto E2?", "Scout won't run this experiment. A veto can't be undone.", "Veto");
      - stop → ("Stop E2?", "The running experiment is killed and recorded as stopped by you. This can't be undone.", "Stop");
      - nil for every other op.
  - `struct LabCommentComposer: View`, with `let target: LabCommentTarget` and
    `let onSubmit: (String) async -> Bool`. It is collapsed behind **Comment** (the Add-comment
    style), shows the byline hint from `CommentAuthor` with the Settings link, and sends with
    `AppShortcut.commit`. A thread-level composer's placeholder says "Comment, or start with Q:
    to ask a new question".

**Wiring:**
- Verb buttons call `LabActions.perform`.
- **Edit** calls `requestOpenKBNote(slug)`, which opens the front page in the KB editor.
- **Open** on an experiment calls `requestOpenKBNote(e.target)`.
- **Veto** and **Stop** show `confirmation` first.
- A stop's `note` shows as a transient `DSBanner` ("The stop is pending: …").

- [ ] **Step 1: Write the failing tests** in `LabActionsTests`, using a `LabWriter` over the Task 5
  recording runner and a temp vault, and a real `VaultUndoController`:
  - `opForVerb`:
    - `.approve` → `.approve(slug:)`;
    - `.veto` with eid "E2" → `.veto(slug:eid:"E2")`;
    - `.stop` → `.stop`;
    - `.edit`, `.open` and `.comment` → nil.
  - `confirmationOnlyForVetoAndStop`: the exact tuples for veto and stop, nil for approve, pause
    and comment.
  - `performRegistersUndo`: perform approve → returns true, and the `UndoManager` can undo. After
    the undo, the front page bytes equal the pre-approve bytes.
  - `performVetoNotesNotUndoable`: perform veto → returns true, `undoManager.canUndo == false`,
    and the controller recorded `.ownerRecord`.
  - `performFailureSetsAProblem`: the runner exits 1 with `Error: cannot approve an active thread`
    → returns false, and `undo.problem?.message` contains "cannot approve an active thread".
  - `performRefreshesTheList`: one extra `lab list` call follows a successful write.
- [ ] **Step 2: Run the suite; it fails.**
- [ ] **Step 3: Implement** `LabActions` and `LabCommentComposer`, and wire the page.
- [ ] **Step 4: Run** `LabActionsTests`, `LabListViewTests`, `VaultUndoControllerTests`,
  `ButtonStyleGuardTests` and `AccessibilityFoundationTests`. All pass.
- [ ] **Step 5: Launch the app once** against the temp fixture vault from Task 6, which must be a
  git repo (`git init` plus one commit), with a scoutctl that can write it. Then:
  - approve a proposed copy of the fixture thread;
  - comment on Q3, then undo the comment;
  - pause, then resume.

  After each, confirm the page updates and `git log` holds one `lab: …` commit. Put the log in
  the report. Never use `~/Scout`.
- [ ] **Step 6: Commit** `feat(app): Lab owner verbs, comments and undo`.

### Task 9: Docs, changelog and the PR body

**Files:**
- Modify: `apps/macos/README.md`. Lines ~11 and ~112 name "Wishlist + Research tabs"; describe
  the Lab tab instead.
- Create: `apps/macos/changelog.d/lab-plan-3.added.md`:
  - `- **The Lab tab.** Follow Scout's research threads: each thread's question, what is understood, its open questions, experiments and timeline. Approve or reject proposed threads, pause, resume, close or reopen them, comment on a thread or a single question, and veto or stop an experiment.`
- Create: `apps/macos/changelog.d/lab-plan-3.removed.md`:
  - `- **The Research tab** and its research-queue folder setting. The Lab tab replaces them.`
- Check: `scripts/coverage-floor.txt` isn't lowered.

- [ ] **Step 1: Write the README and fragment changes.**
- [ ] **Step 2: Run every suite this plan touched**, one `-only-testing` per suite:
  - `LabContractTests`, `LabServiceTests`, `LabListModelTests`, `LabWriterTests`,
    `LabThreadModelTests`, `LabActionsTests`, `LabListViewTests`;
  - `PageLayoutTests`, `AccessibilityFoundationTests`, `ComponentSmokeTests`, `ViewSmokeTests`,
    `PerFileTabConfigTests` _(deleted in #812, 2026-11-30: skip)_;
  - `VaultUndoControllerTests`, `ButtonStyleGuardTests`, `CardStyleGuardTests`.

  Also run the engine's `test_lab_contract.py` and `test_lab_summary.py`. CI runs the rest
  (ruling P2-R17).
- [ ] **Step 3: Commit** `docs(app): the Lab tab in the README and changelog`.
- [ ] **Step 4: Report the PR body's parts** for the controller:
  - rulings P3-a–i;
  - the Review Focus items and the tests that cover them;
  - the Task 6 and Task 8 screenshots and `git log`;
  - for Plan 4: the KB `research-queue` tile (`KBOverviewView.swift`) and the `KBGraph` entity
    group, which are still there.
