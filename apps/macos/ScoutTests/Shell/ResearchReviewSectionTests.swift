import SwiftUI
import Testing
@testable import Scout

/// Settings ▸ Research from agents: when the card shows, what the list and one open note say, and how a long
/// note is split. The service runs against a `RuleBasedRunner`, so nothing shells out.
@MainActor
@Suite("Research from agents", .serialized)
struct ResearchReviewSectionTests {
    private func service(_ stdout: String, exit: Int32 = 0) -> InboxReviewService {
        let runner = RuleBasedRunner()
        runner.on(tool: "scoutctl", prefix: ["inbox", "review", "research"], stdout: stdout, exit: exit)
        return InboxReviewService(runner: runner, environment: [:], scoutctl: { URL(fileURLWithPath: "/engine/scoutctl") })
    }

    private func notes() throws -> [InboxReview.Research] {
        try #require(InboxReview.researchList(try InboxReviewTests.part("research", of: "research-review")))
    }

    // MARK: - The card

    @Test func theCardShowsWhileANoteWaitsOrItsSheetIsOpen() {
        func shown(_ waiting: Int, error: String? = nil, folder: Bool = false, reviewing: Bool = false) -> Bool {
            ResearchReviewSection.isShown(waiting: waiting, readError: error, hasFolder: folder, reviewing: reviewing)
        }
        #expect(shown(1) && !shown(0) && !shown(0, folder: true))
        #expect(shown(0, reviewing: true))   // the last note was just decided
        #expect(shown(0, error: "too old", folder: true) && !shown(0, error: "too old"))
    }

    @Test func theFolderIsTheOneResearchComesHomeTo() throws {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("research-card-\(UUID().uuidString)")
        defer { try? FileManager.default.removeItem(at: vault) }
        try FileManager.default.createDirectory(at: vault.appendingPathComponent("knowledge-base/from-agents"),
                                                withIntermediateDirectories: true)
        #expect(!ResearchReviewSection.hasFolder(vault))
        try FileManager.default.createDirectory(at: vault.appendingPathComponent("knowledge-base/from-agents/agnes"),
                                                withIntermediateDirectories: true)
        #expect(ResearchReviewSection.hasFolder(vault))
    }

    @Test func theCardCountsTheNotesAndOffersReview() async throws {
        let svc = service(try InboxReviewTests.researchList())
        await svc.loadResearch()
        let nodes = await AccessibilityTree.nodes(
            of: ResearchReviewSection(service: svc, vault: URL(fileURLWithPath: "/nowhere")))
        #expect(nodes.shows("Research from agents") && nodes.shows("3 waiting"))
        #expect(nodes.contains { $0.role == "AXButton" && $0.label == "Review" && $0.isEnabled })
    }

    // MARK: - The sheet

    @Test func theSheetListsEachNoteByTitleAgentAndDate() async throws {
        let svc = service(try InboxReviewTests.researchList())
        await svc.loadResearch()
        let nodes = await AccessibilityTree.nodes(of: ResearchReviewSheet(service: svc))
        let buttons = nodes.filter { $0.role == "AXButton" }.map(\.label)
        #expect(buttons == [   // no Accept: that comes only under a note's whole text
            #"How solar\u{00A0}tariffs work, Research helper, "# + ResearchReviewSheet.saved("2026-12-15T11:30:00Z"),
            "Which heat pumps are quiet, Research helper, " + ResearchReviewSheet.saved("2026-12-15T10:00:00Z"),
            "2026-12-15-\(InboxReviewTests.broken).md",   // no agent, no date: no blanks
            "Refresh", "Done",
        ])
    }

    @Test func anEmptyListSaysSoButNotWhenItCouldNotBeRead() async throws {
        let empty = service("[]")
        await empty.loadResearch()
        #expect(await AccessibilityTree.nodes(of: ResearchReviewSheet(service: empty)).shows("No research waits for you."))
        let failing = service("", exit: 1)
        await failing.loadResearch()
        let nodes = await AccessibilityTree.nodes(of: ResearchReviewSheet(service: failing))
        #expect(!nodes.shows("No research waits for you."))
        #expect(nodes.shows(try #require(failing.researchMessage)))
    }

    @Test func anOpenNoteShowsItsWholeTextThenTheDecision() async throws {
        let note = try notes()[0]
        let nodes = await AccessibilityTree.nodes(
            of: ResearchNoteView(note: note, work: nil, accept: {}, reject: {}))
        #expect(nodes.shows(note.text))
        #expect(nodes.shows("Run: https://agnes.example.com/runs/1") && !nodes.contains { $0.role == "AXLink" })
        let text = try #require(nodes.firstIndex { $0.value.contains(note.text) || $0.label.contains(note.text) })
        let accept = try #require(nodes.firstIndex { $0.role == "AXButton" && $0.label == "Accept" })
        let reject = try #require(nodes.firstIndex { $0.role == "AXButton" && $0.label == "Reject" })
        #expect(text < accept && accept < reject)
    }

    /// The open note is the one the owner read, whatever a later read says, so a refusal can leave text on screen that
    /// the note no longer holds. Then the sheet goes back to the list, where the owner opens it again; the engine's
    /// word for it counts even when the list couldn't be read again.
    @Test func aDecisionLeavesTheNoteOnlyWhenItIsDecidedOrHasChanged() throws {
        let list = try notes()
        let changed = try InboxReviewTests.note(InboxReviewTests.first, ["sha256": String(repeating: "e", count: 64)])
        func leaves(_ note: InboxReview.Research, _ outcome: InboxReviewService.ResearchOutcome,
                    _ now: [InboxReview.Research]) -> Bool {
            ResearchReviewSheet.leaves(note, after: outcome, now: now)
        }
        #expect(leaves(list[0], .decided, list))
        #expect(leaves(list[0], .refused(code: "note_changed"), list))   // the re-read failed: the list is the old one
        #expect(leaves(list[0], .refused(code: "not_waiting"), list))
        #expect(!leaves(list[0], .refused(code: "dirty"), list))         // still there to read, and to decide later
        #expect(!leaves(list[0], .failed, list))
        #expect(leaves(changed, .refused(code: "dirty"), list))          // the list has another text for it
        #expect(leaves(list[0], .failed, [list[1]]))                     // it is gone
    }

    /// An agent's title has no length limit: the list shows the start of it, the note all of it, in pieces.
    @Test func aLongTitleIsClippedInTheListAndWholeInTheNote() throws {
        let title = String(repeating: "Tariffs pay per kWh. ", count: 5_000)
        let row = ResearchReviewSheet.rowTitle(title)
        #expect(row.count <= ResearchReviewSheet.rowTitleLength + 1 && row.hasSuffix("…"))
        #expect(title.hasPrefix(row.dropLast()))
        #expect(ResearchReviewSheet.rowTitle("How tariffs work") == "How tariffs work")
        let shown = ResearchNoteView.Shown(try InboxReviewTests.note(InboxReviewTests.first, ["title": title]))
        #expect(shown.title.count > 1 && shown.title.joined() == title)
        #expect(shown.text == ResearchNoteView.pieces(shown.note.text))
    }

    @Test func aNoteWithNoAgentRunOrDateLeavesThoseLinesOut() async throws {
        let nodes = await AccessibilityTree.nodes(
            of: ResearchNoteView(note: try notes()[2], work: nil, accept: {}, reject: {}))
        #expect(nodes.shows("title: Broken"))
        for line in ["Agent:", "Saved", "Run:"] { #expect(!nodes.shows(line), "\(line)") }
    }

    @Test func aDateThatIsNotOneIsShownAsItIs() {
        #expect(ResearchReviewSheet.saved("last Tuesday") == "last Tuesday")
        #expect(ResearchReviewSheet.saved("2026-12-15T11:30:00Z")
                == Date(timeIntervalSince1970: 1_797_334_200).formatted(date: .abbreviated, time: .shortened))
    }

    // MARK: - A long note

    @Test func aLongNoteIsSplitWithNothingLeftOut() {
        let lines = (0..<1_000).map { "Line \($0) says something about tariffs." }.joined(separator: "\n")
        let pieces = ResearchNoteView.pieces(lines)
        #expect(pieces.count > 1 && pieces.joined(separator: "\n") == lines)
        #expect(ResearchNoteView.pieces("one\n\n\ntwo") == ["one\n\n\ntwo"] && ResearchNoteView.pieces("").isEmpty)
    }

    /// One paragraph can be the whole note: it is cut at a space, where the text would wrap anyway.
    @Test func aLongLineIsSplitAtSpacesWithNothingLeftOut() {
        let line = String(repeating: "tariffs pay per kWh ", count: 5_000)
        let pieces = ResearchNoteView.pieces(line)
        #expect(pieces.count > 1 && pieces.allSatisfy { $0.count <= ResearchNoteView.pieceLength })
        #expect(pieces.joined() == line && pieces.dropLast().allSatisfy { $0.hasSuffix(" ") })
        let unbroken = String(repeating: "x", count: 100_000)
        #expect(ResearchNoteView.pieces(unbroken).joined() == unbroken && ResearchNoteView.pieces(unbroken).count > 1)
    }
}
