import Foundation
import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("A change in plain words, and its exact edit", .serialized)
struct ChangeDescriptionTests {
    private static let now = Date(timeIntervalSince1970: 1_795_000_000)   // 2026-11-18 UTC

    private static var utc: Calendar {
        var calendar = Calendar(identifier: .gregorian)
        calendar.timeZone = TimeZone(identifier: "UTC")!
        return calendar
    }

    /// A `YYYY-MM-DD` day as the page words it, in whatever language the test machine uses.
    private static func day(_ ymd: String) -> String {
        let parts = ymd.split(separator: "-").compactMap { Int($0) }
        let date = utc.date(from: DateComponents(year: parts[0], month: parts[1], day: parts[2]))!
        return FlaggedEdits.day(date, now: now, calendar: utc)
    }

    private static func row(
        _ n: Int = 1, kind: String = "phase", lane: String = "dreaming", files: [String] = [],
        test: [String: Any] = [:], why: [String: Any]? = nil, governance: Bool = false, backfilled: Bool = false,
        reverts: String? = nil, bypass: [String] = [], summary: String = "Say so when a search finds nothing"
    ) throws -> ChangeRow {
        var object: [String: Any] = [
            "id": String(format: "chg-%012d", n), "kind": kind, "summary": summary, "commit": "abc1234",
            "ts": "2026-11-16T12:00:00+00:00", "author_lane": lane, "files": files, "test": test,
            "governance": governance, "backfilled": backfilled, "governance_bypass": bypass,
        ]
        if let why { object["why"] = why }
        if let reverts { object["reverts"] = reverts }
        return try JSONDecoder().decode(ChangeRow.self, from: JSONSerialization.data(withJSONObject: object))
    }

    // MARK: - What kind of change it is

    @Test("an update, a change Scout made and a change the owner made each say which they are")
    func kindLineSaysWhoMadeItAndToWhat() throws {
        #expect(ChangeDescription.kindLine(try Self.row(kind: "upgrade", lane: "update")) == "An update of Scout itself.")
        // The lane alone marks an update, whatever kind the files made it.
        #expect(ChangeDescription.kindLine(try Self.row(kind: "driver", lane: "update")) == "An update of Scout itself.")
        #expect(ChangeDescription.kindLine(try Self.row(kind: "brain-edit", lane: "dreaming"))
                == "A change Scout made to its own instructions, during a dreaming run.")
        #expect(ChangeDescription.kindLine(try Self.row(kind: "brain-edit", lane: "interactive"))
                == "A change you made to Scout's instructions, in one of your own sessions.")
        #expect(ChangeDescription.kindLine(try Self.row(kind: "driver", lane: "work"))
                == "A change Scout made to the scripts that run it, during a work session.")
        #expect(ChangeDescription.kindLine(try Self.row(kind: "kb-structure", lane: "consolidation"))
                == "Scout moved or renamed notes in the knowledge base, during a consolidation.")
        #expect(ChangeDescription.kindLine(try Self.row(kind: "wishlist-done", lane: "research"))
                == "Scout finished an item on its wish list, during a research run.")
        #expect(ChangeDescription.kindLine(try Self.row(kind: "rollback", lane: "briefing"))
                == "Scout took back an earlier change, during a briefing.")
        // A kind or a lane this build doesn't know is still a sentence, with no engine word in it.
        #expect(ChangeDescription.kindLine(try Self.row(kind: "something-new", lane: "run"))
                == "A change Scout made to how it works.")
        #expect(ChangeDescription.kindLine(try Self.row(kind: "something-new", lane: "")) == "A change Scout made to how it works.")
    }

    @Test("a change that waited for the owner's OK says so; one that skipped it is reported, not asked about")
    func approvalAndFlagLines() throws {
        let approved = try Self.row(governance: true)
        #expect(ChangeDescription.approvedLine(approved)
                == "It changes what Scout may do on its own. Changes like this wait for your OK, and can't be undone from here.")
        #expect(ChangeDescription.flagLine(approved) == nil)
        let flagged = try Self.row(bypass: ["section:privacy", "term:privacy", "section:approval"])
        #expect(ChangeDescription.flagLine(flagged) == "It changed privacy rules and who approves what without asking.")
        #expect(!(ChangeDescription.flagLine(flagged) ?? "").contains("?"))
        // Never both: a flagged change is not said to have waited.
        #expect(ChangeDescription.approvedLine(try Self.row(governance: true, bypass: ["section:privacy"])) == nil)
        let plain = try Self.row()
        #expect(ChangeDescription.approvedLine(plain) == nil && ChangeDescription.flagLine(plain) == nil)
    }

    // MARK: - Its trial

    @Test("the trial line says where the trial stands, or why there is none")
    func trialLine() throws {
        func line(_ row: ChangeRow) -> String? { ChangeDescription.trialLine(row, now: Self.now, calendar: Self.utc) }
        #expect(line(try Self.row(test: ["state": "testing", "review_on": "2026-11-29"])) == "On trial until \(Self.day("2026-11-29")).")
        #expect(line(try Self.row(test: ["state": "testing"])) == "On trial.")
        #expect(line(try Self.row(test: ["state": "testing", "review_on": "soon"])) == "On trial.")
        #expect(line(try Self.row(test: ["state": "done", "verdict": "helped", "review_on": "2026-11-10"]))
                == "Its trial ended on \(Self.day("2026-11-10")): it looks like it helped.")
        #expect(line(try Self.row(test: ["state": "done", "verdict": "hurt", "review_on": "2026-11-10"]))
                == "Its trial ended on \(Self.day("2026-11-10")): it looks like it made things worse.")
        #expect(line(try Self.row(test: ["state": "done", "verdict": "no clear effect", "review_on": "2025-11-10"]))
                == "Its trial ended on \(Self.day("2025-11-10")), with no clear effect either way.")
        #expect(Self.day("2025-11-10").contains("2025") && !Self.day("2026-11-10").contains("2026"))
        #expect(line(try Self.row(test: ["state": "done", "verdict": "can't tell"]))
                == "Its trial has ended, and Scout can't tell whether it helped.")
        #expect(line(try Self.row(test: ["state": "done"])) == "Its trial has ended.")
        // No trial: each kind of change says why, and that Undo is not on offer.
        #expect(line(try Self.row(kind: "upgrade", lane: "update")) == "Updates aren't put on trial, and can't be undone from here.")
        #expect(line(try Self.row(lane: "interactive")) == "Your own changes aren't put on trial, and Scout doesn't undo them.")
        #expect(line(try Self.row(backfilled: true))
                == "This change is from before Scout began running trials, so it can't be undone from here.")
        #expect(line(try Self.row()) == "This change wasn't put on trial, so it can't be undone from here.")
        // The undo line already says everything for these two.
        #expect(line(try Self.row(kind: "rollback", reverts: "chg-000000000002")) == nil)
        #expect(line(try Self.row(test: ["state": "done", "verdict": "rolled back", "rolled_back_by": "chg-000000000009"])) == nil)
    }

    @Test("the lines under the title come in one order and say nothing an engine would")
    func aboutLines() throws {
        let undo = try Self.row(4, kind: "rollback", reverts: "chg-000000000001", summary: "Take the search change back")
        let undone = try Self.row(1, kind: "brain-edit", test: ["state": "done", "verdict": "rolled back", "rolled_back_by": "chg-000000000004"])
        let rows = [undo, undone]
        #expect(ChangeDescription.aboutLines(undone, in: rows, pending: false, now: Self.now, calendar: Self.utc) == [
            "A change Scout made to its own instructions, during a dreaming run.",
            "Rolled back by \u{201C}Take the search change back\u{201D}.",
        ])
        #expect(ChangeDescription.aboutLines(undo, in: rows, pending: false, now: Self.now, calendar: Self.utc) == [
            "Scout took back an earlier change, during a dreaming run.",
            "This change takes back \u{201C}Say so when a search finds nothing\u{201D}.",
        ])
        let trial = try Self.row(2, kind: "driver", test: ["state": "testing", "review_on": "2026-11-29"])
        #expect(ChangeDescription.aboutLines(trial, in: [trial], pending: true, now: Self.now, calendar: Self.utc) == [
            "A change Scout made to the scripts that run it, during a dreaming run.",
            DetailModel.undoQueuedMessage,
            "On trial until \(Self.day("2026-11-29")).",
        ])
        for line in ChangeDescription.aboutLines(trial, in: [trial], pending: false, now: Self.now, calendar: Self.utc) {
            #expect(!line.contains("chg-") && !line.contains("driver") && !line.contains("not-tested"), "\(line)")
        }
    }

    // MARK: - What the owner can do

    @Test("Undo is offered only for a change Scout could take back")
    func undoIsOfferedOnlyWhereItApplies() throws {
        let trial = try Self.row(test: ["state": "testing"])
        #expect(ChangeDescription.offersUndo(trial))
        #expect(ChangeDescription.undoNote(trial, verified: true) == nil)
        #expect(ChangeDescription.undoNote(trial, verified: false) == "Undo is off until Scout can check this history against git.")
        for none in [
            try Self.row(kind: "upgrade", lane: "update"),
            try Self.row(lane: "interactive"),
            try Self.row(test: ["state": "testing"], governance: true),
            try Self.row(test: ["state": "done", "verdict": "rolled back", "rolled_back_by": "chg-000000000009"]),
        ] {
            #expect(!ChangeDescription.offersUndo(none), "\(none.kind) \(none.authorLane)")
            #expect(ChangeDescription.undoNote(none, verified: false) == nil)
        }
    }

    @Test("\"This verdict is wrong\" needs a judgement to disagree with")
    func disputeNeedsAVerdict() throws {
        #expect(ChangeDescription.canDispute(try Self.row(test: ["state": "done", "verdict": "helped"])))
        #expect(ChangeDescription.canDispute(try Self.row(test: ["state": "done", "verdict": "hurt", "suspect": true])))
        #expect(ChangeDescription.canDispute(try Self.row(test: ["state": "done", "verdict": "no clear effect"])))
        // No verdict yet, none ever, already answered, or "undone" (a fact, not a judgement).
        #expect(!ChangeDescription.canDispute(try Self.row(test: ["state": "testing"])))
        #expect(!ChangeDescription.canDispute(try Self.row(kind: "upgrade", lane: "update")))
        #expect(!ChangeDescription.canDispute(try Self.row(test: ["state": "done", "verdict": "hurt", "marked_wrong": true])))
        #expect(!ChangeDescription.canDispute(try Self.row(test: ["state": "done", "verdict": "rolled back", "rolled_back_by": "chg-000000000009"])))
        #expect(!ChangeDescription.canDispute(try Self.row(test: ["state": "done", "verdict": "rolled back"])))
    }

    @Test("the foot of the detail says nothing twice")
    func notesSayNothingTwice() throws {
        let marked = try Self.row(test: ["state": "done", "verdict": "hurt", "marked_wrong": true])
        #expect(ChangeDescription.notes(marked, verified: true, message: DetailModel.wrongRecordedMessage, saidAbove: [])
                == ["You marked this verdict as wrong."])
        #expect(ChangeDescription.notes(marked, verified: false, message: nil, saidAbove: [])
                == ["You marked this verdict as wrong.", "Undo is off until Scout can check this history against git."])
        let trial = try Self.row(test: ["state": "testing"])
        // The queued-undo sentence is already under the title.
        #expect(ChangeDescription.notes(trial, verified: true, message: DetailModel.undoQueuedMessage,
                                        saidAbove: [DetailModel.undoQueuedMessage]).isEmpty)
        #expect(ChangeDescription.notes(trial, verified: true, message: "Scout is running right now.", saidAbove: [])
                == ["Scout is running right now."])
        #expect(ChangeDescription.notes(try Self.row(), verified: true, message: nil, saidAbove: []).isEmpty)
    }

    // MARK: - What it touched

    @Test("files are said in plain words, grouped by what they are, never as paths")
    func filesInPlainWords() {
        #expect(ChangeDescription.filesPhrase(["SKILL.md"]) == "the main instructions")
        #expect(ChangeDescription.filesPhrase(["RESEARCH.md", "DREAMING.md", "SKILL.md", "RESPOND.md"])
                == "the main instructions, the dreaming instructions, the research instructions and the instructions for replying to messages")
        #expect(ChangeDescription.filesPhrase(["scripts/check-clock.py"]) == "the script \u{201C}Check clock\u{201D}")
        #expect(ChangeDescription.filesPhrase(["scripts/a.py", "scripts/b.sh"]) == "2 scripts")
        #expect(ChangeDescription.filesPhrase(["docs/wishlist/red-carry.md"]) == "the wish-list item \u{201C}Red carry\u{201D}")
        // Layout v2 keeps the same files under scout/.
        #expect(ChangeDescription.filesPhrase(["scout/brain/SKILL.md"]) == "the main instructions")
        #expect(ChangeDescription.filesPhrase(["scout/scripts/check-clock.py"]) == "the script \u{201C}Check clock\u{201D}")
        #expect(ChangeDescription.filesPhrase(["scout/records/wishlist/red-carry.md"]) == "the wish-list item \u{201C}Red carry\u{201D}")
        // Scout's records are named as that, not counted as "other files" (on v1 they were notes).
        #expect(ChangeDescription.filesPhrase(["scout/records/session-log/2031-03.md", "scout/records/scout-mistake-audit.md"])
                == "Scout's own records")
        #expect(ChangeDescription.filesPhrase(["knowledge-base/work/topics/a.md", "scout/records/connector-health.md"])
                == "the note \u{201C}a\u{201D} and Scout's own records")
        #expect(ChangeDescription.filesPhrase(["knowledge-base/topics/a.md"]) == "the note \u{201C}a\u{201D}")
        #expect(ChangeDescription.filesPhrase(["knowledge-base/topics/a.md", "knowledge-base/topics/b.md", "knowledge-base/people/c.md"]) == "3 notes")
        #expect(ChangeDescription.filesPhrase(["scout-config.yaml", "action-items/action-items-2026-11-16.md", "README.md", "SKILL.md"])
                == "the main instructions, Scout's settings, the action items and 1 other file")
        // The same file twice is one file; nothing recognisable is no phrase at all.
        #expect(ChangeDescription.filesPhrase(["SKILL.md", "SKILL.md"]) == "the main instructions")
        #expect(ChangeDescription.filesPhrase(["README.md", ".gitignore"]) == nil)
        #expect(ChangeDescription.filesPhrase([]) == nil)
        let all = ChangeDescription.filesPhrase(["SKILL.md", "scripts/a.py", "scripts/b.sh", "docs/wishlist/x.md", "knowledge-base/a.md"]) ?? ""
        for raw in [".md", ".py", ".sh", "/", "SKILL"] { #expect(!all.contains(raw), "\(raw) in \(all)") }
    }

    @Test("the changed line counts the files, and adds the lines once the exact edit has been read")
    func changedLine() throws {
        let one = try Self.row(files: ["SKILL.md"])
        #expect(ChangeDescription.changedLine(one) == "Changed 1 file: the main instructions.")
        let three = try Self.row(files: ["SKILL.md", "scripts/a.py", "scripts/b.py"])
        #expect(ChangeDescription.changedLine(three) == "Changed 3 files: the main instructions and 2 scripts.")
        #expect(ChangeDescription.changedLine(try Self.row(files: ["README.md", "Makefile"])) == "Changed 2 files.")
        #expect(ChangeDescription.changedLine(try Self.row()) == nil)

        let edit = EditSummary.parse("""
        diff --git a/SKILL.md b/SKILL.md
        --- a/SKILL.md
        +++ b/SKILL.md
        @@ -1,2 +1,3 @@
         kept
        -old
        +new
        +more
        """)
        #expect(ChangeDescription.changedLine(one, edit: edit) == "Changed 1 file: the main instructions. 2 lines added, 1 removed.")
        // The engine prints the edit only for some of a change's files: the counts say which part they cover.
        let wider = try Self.row(files: ["SKILL.md", "knowledge-base/topics/a.md", "knowledge-base/topics/b.md"])
        #expect(ChangeDescription.changedLine(wider, edit: edit)
                == "Changed 3 files: the main instructions and 2 notes. Scout keeps the exact lines for part of it (the main instructions). 2 lines added, 1 removed.")
        // A row that lists no files still gets a sentence from the edit itself.
        #expect(ChangeDescription.changedLine(try Self.row(), edit: edit) == "Changed 1 file: the main instructions. 2 lines added, 1 removed.")
        let cut = EditSummary.parse("--- a/SKILL.md\n+++ b/SKILL.md\n+new\n\u{2026} (diff cut at 256 KB)\n")
        #expect(ChangeDescription.changedLine(one, edit: cut)
                == "Changed 1 file: the main instructions. 1 line added. The edit is too long to read in full, so this counts only its first part.")
        // An edit with nothing in it adds nothing.
        #expect(ChangeDescription.changedLine(one, edit: EditSummary.parse("")) == "Changed 1 file: the main instructions.")
    }

    // MARK: - Whether a card opens anything

    @Test("a change with nothing more to say than its card opens no detail")
    func aBareChangeOpensNothing() throws {
        let bare = try Self.row(1)
        #expect(!ChangeDescription.hasMoreThanItsRow(bare))
        let more: [ChangeRow] = [
            try Self.row(2, files: ["SKILL.md"]),
            try Self.row(3, test: ["state": "testing"]),
            try Self.row(4, kind: "rollback", reverts: "chg-000000000002"),
            try Self.row(5, governance: true),
            try Self.row(6, bypass: ["section:privacy"]),
            try Self.row(7, why: ["type": "pattern", "ref": "pattern-1", "gloss": "A mistake that kept recurring", "inferred": false]),
            try Self.row(8, why: ["type": "wishlist", "ref": "red-carry", "gloss": "Red items carried with no reply", "inferred": false]),
        ]
        for row in more { #expect(ChangeDescription.hasMoreThanItsRow(row), "\(row.id)") }
        // A recorded reason of any other kind is already on the card.
        #expect(!ChangeDescription.hasMoreThanItsRow(try Self.row(9, why: ["type": "owner-ask", "ref": "x", "gloss": "You asked", "inferred": false])))
        let rows = [bare] + more
        #expect(!ChangeDescription.opens(bare.id, in: rows))
        #expect(ChangeDescription.opens(more[0].id, in: rows))
        // A change that is no longer in the list opens nothing, so no sheet ever says only "no longer in the list".
        #expect(!ChangeDescription.opens("chg-00000000ffff", in: rows))
        #expect(!ChangeDescription.opens(more[0].id, in: []))
    }

    @Test("\"Technical details\" is offered when the change lists files, or once its edit was asked for")
    func technicalDetailsOffer() throws {
        #expect(ChangeDescription.offersEdit(try Self.row(files: ["SKILL.md"]), asked: false))
        #expect(!ChangeDescription.offersEdit(try Self.row(), asked: false))
        #expect(ChangeDescription.offersEdit(try Self.row(), asked: true))
        #expect(EditDetailsView.loadsOnOpen(.idle))
        #expect(EditDetailsView.loadsOnOpen(.failed("Couldn't run Scout's engine.")))   // opening again tries again
        #expect(!EditDetailsView.loadsOnOpen(.loading))
        #expect(!EditDetailsView.loadsOnOpen(.loaded("+x\n")))
    }

    @Test("a card draws the same words whether or not it has a detail to open")
    func aCardWithNoDetailStillSaysItsSummary() async throws {
        let bare = try Self.row(1)
        func shown(_ card: ChangeCard) async -> String {
            await AccessibilityTree.nodes(of: card.frame(width: 700), size: CGSize(width: 700, height: 200))
                .flatMap { [$0.label, $0.value] }.joined(separator: "\n")
        }
        let plain = await shown(ChangeCard(row: bare, onOpen: nil))
        let button = await shown(ChangeCard(row: bare, onOpen: {}))
        #expect(plain.contains(bare.summary), "\(plain)")
        #expect(button.contains(bare.summary), "\(button)")
    }

    // MARK: - The exact edit

    @Test("the engine's diff is read as files, counts and marked lines")
    func parsesTheEnginesDiff() {
        let edit = EditSummary.parse("""
        diff --git a/SKILL.md b/SKILL.md
        index 1111111..2222222 100644
        --- a/SKILL.md
        +++ b/SKILL.md
        @@ -1,3 +1,4 @@
         kept
        -old
        +new
        +more
        \\ No newline at end of file
        diff --git a/scripts/a.py b/scripts/a.py
        new file mode 100644
        index 0000000..3333333
        --- /dev/null
        +++ b/scripts/a.py
        @@ -0,0 +1,2 @@
        +x
        +y
        diff --git a/knowledge-base/old.md b/knowledge-base/new.md
        similarity index 100%
        rename from knowledge-base/old.md
        rename to knowledge-base/new.md
        diff --git a/scripts/gone.sh b/scripts/gone.sh
        deleted file mode 100755
        --- a/scripts/gone.sh
        +++ /dev/null
        @@ -1 +0,0 @@
        -bye

        """)
        #expect(edit.files == [
            EditSummary.File(path: "SKILL.md", added: 2, removed: 1),
            EditSummary.File(path: "scripts/a.py", added: 2, removed: 0),
            EditSummary.File(path: "knowledge-base/new.md", added: 0, removed: 0),
            EditSummary.File(path: "scripts/gone.sh", added: 0, removed: 1),
        ])
        #expect(edit.added == 4 && edit.removed == 2)
        #expect(!edit.cut)
        #expect(edit.lines.filter { $0.kind == .added }.map(\.text) == ["+new", "+more", "+x", "+y"])
        #expect(edit.lines.filter { $0.kind == .removed }.map(\.text) == ["-old", "-bye"])
        #expect(edit.lines.filter { $0.kind == .context }.map(\.text) == [" kept"])
        // File headers and position markers are neither added nor removed lines, whatever they start with.
        for text in ["--- a/SKILL.md", "+++ b/SKILL.md", "--- /dev/null", "+++ /dev/null", "@@ -1,3 +1,4 @@", "\\ No newline at end of file"] {
            #expect(edit.lines.contains(EditSummary.Line(kind: .header, text: text)), "\(text)")
        }
    }

    @Test("a removed line that looks like a file header is still a removed line")
    func aDashedLineInsideAFileIsContent() {
        let edit = EditSummary.parse("""
        diff --git a/SKILL.md b/SKILL.md
        --- a/SKILL.md
        +++ b/SKILL.md
        @@ -1,2 +1,2 @@
        --- a rule line
        +++ another
        """)
        #expect(edit.files == [EditSummary.File(path: "SKILL.md", added: 1, removed: 1)])
    }

    @Test("a diff without the git header line, an empty one, and one the engine cut")
    func otherShapes() {
        let bare = EditSummary.parse("--- a/x\n+++ b/x\n-old\n+new\n--- a/y\n+++ b/y\n+z\n")
        #expect(bare.files == [EditSummary.File(path: "x", added: 1, removed: 1), EditSummary.File(path: "y", added: 1, removed: 0)])
        let empty = EditSummary.parse("\n")
        #expect(empty.files.isEmpty && empty.lines.isEmpty && !empty.cut)
        let cut = EditSummary.parse("diff --git a/SKILL.md b/SKILL.md\n--- a/SKILL.md\n+++ b/SKILL.md\n@@ -1 +1 @@\n+new\n\u{2026} (diff cut at 256 KB)\n")
        #expect(cut.cut)
        #expect(cut.added == 1)
        #expect(!cut.lines.contains { $0.text.contains("diff cut") })   // said in words, not shown as a line
    }

    @Test("line counts in words")
    func lineCountsInWords() {
        #expect(EditSummary.lineCounts(added: 12, removed: 3) == "12 lines added, 3 removed.")
        #expect(EditSummary.lineCounts(added: 1, removed: 0) == "1 line added.")
        #expect(EditSummary.lineCounts(added: 0, removed: 1) == "1 line removed.")
        #expect(EditSummary.lineCounts(added: 0, removed: 0) == "No lines were added or removed.")
    }

    @Test("a long edit shows its first lines until Show all")
    func longEditsAreFolded() {
        let short = EditSummary.parse("--- a/x\n+++ b/x\n" + (1...10).map { "+line \($0)" }.joined(separator: "\n"))
        #expect(short.foldedAwayCount == 0)
        #expect(short.visibleLines(showAll: false).count == 12)
        let long = EditSummary.parse("--- a/x\n+++ b/x\n" + (1...500).map { "+line \($0)" }.joined(separator: "\n"))
        #expect(long.lines.count == 502)
        #expect(long.visibleLines(showAll: false).count == EditSummary.foldedLineCount)
        #expect(long.foldedAwayCount == 502 - EditSummary.foldedLineCount)
        #expect(long.visibleLines(showAll: true).count == 502)
        #expect(long.added == 500)   // the counts cover the whole edit, folded or not
        #expect(EditSummary.showAllLabel(502) == "Show all 502 lines")
    }

    // MARK: - A box as tall as its content

    @Test("a fitted box is as tall as its content, up to its limit")
    func fittedHeight() {
        #expect(FittedHeight.of(content: 120, estimate: 240, maxHeight: 540) == 120)
        #expect(FittedHeight.of(content: 120.2, estimate: 240, maxHeight: 540) == 121)
        #expect(FittedHeight.of(content: 2_000, estimate: 240, maxHeight: 540) == 540)
        #expect(FittedHeight.of(content: nil, estimate: 240, maxHeight: 540) == 240)   // before the first measure
        #expect(FittedHeight.of(content: nil, estimate: 900, maxHeight: 540) == 540)
        #expect(FittedHeight.of(content: 0, estimate: 240, maxHeight: 540) == 1)
    }

    @Test("closed, the section shows its title and none of the raw lines, even with the edit already loaded")
    func technicalDetailsStartClosed() async {
        func shown(_ view: EditDetailsView) async -> [String] {
            await AccessibilityTree.nodes(of: view.frame(width: 560), size: CGSize(width: 560, height: 600))
                .flatMap { [$0.label, $0.value] }.filter { !$0.isEmpty }
        }
        let raw = "--- a/x\n+++ b/x\n-old\n+new\n"
        let closed = await shown(EditDetailsView(state: .loaded(raw), edit: EditSummary.parse(raw), load: {}))
        let text = closed.joined(separator: "\n")
        #expect(text.contains(EditDetailsView.title), "\(text)")
        #expect(!text.contains("+new") && !text.contains(EditDetailsView.caption), "\(text)")
    }
}
