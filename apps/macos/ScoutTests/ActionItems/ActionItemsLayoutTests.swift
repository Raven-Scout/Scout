import Foundation
import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("Action Items layout")
struct ActionItemsLayoutTests {
    @Test func aBindingWritesThroughUpdate() throws {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("bind-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: vault, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: vault) }
        let service = DisplayProfileService(scoutDirectory: vault, fileEvents: InjectableFS())
        service.binding(\.fields.comments).wrappedValue = true
        #expect(service.profile.actionItems.fields.comments)
        #expect(FileManager.default.fileExists(atPath: service.fileURL.path))
    }

    @Test func theBoardIsSortedButNeverMerged() {
        let section = SmokeFixtures.section(kind: .todo, tasks: [
            SmokeFixtures.task(subject: "Book travel"), SmokeFixtures.task(subject: "Ask Priya"),
        ])
        var display = ActionItemsDisplay()
        display.sort = .alphabetical
        display.grouping = .none
        let layout = ActionItemsLayout.make(document: [section], filtered: [section], display: display)
        #expect(layout.list.sections.map(\.kind) == [.neutral])
        let todo = layout.boardColumns.first { $0.kind == .todo }
        #expect(todo?.tasks.map(\.subject) == ["Ask Priya", "Book travel"])
    }

    /// The View menu shows only what applies in the current mode
    /// (Raven-Scout/Scout#347 §2.3). Topics has its own order, grouping and
    /// fixed-height rows, and doesn't read the display fields yet, so it gets none.
    @Test(arguments: [
        (ActionItemsViewMode.list, [ActionItemsDisplayMenu.Option.sort, .group, .density, .fields]),
        (.board, [.sort, .density, .fields]),
        (.topics, []),
    ])
    func theViewMenuFollowsTheMode(_ mode: ActionItemsViewMode, _ options: [ActionItemsDisplayMenu.Option]) {
        #expect(ActionItemsDisplayMenu.options(for: mode) == options)
    }

    @Test func theDefaultProfileLeavesTheSectionsAlone() {
        let sections = [SmokeFixtures.section(kind: .urgent), SmokeFixtures.section(kind: .todo)]
        #expect(ActionItemsLayout.isPassThrough(ActionItemsDisplay()))
        var sorted = ActionItemsDisplay()
        sorted.sort = .alphabetical
        #expect(!ActionItemsLayout.isPassThrough(sorted))
        let layout = ActionItemsLayout.make(document: sections, filtered: sections, display: ActionItemsDisplay())
        #expect(layout.list.sections == sections)
    }

    /// The Board's columns are the statuses, so it ignores the status filter: under the default Open
    /// filter a done action item is still in the Done column. The section chips and the search still apply.
    @Test func theBoardShowsEveryStatusUnderTheOpenFilter() {
        let todo = SmokeFixtures.section(kind: .todo, tasks: [
            SmokeFixtures.task(subject: "Ask Priya"), SmokeFixtures.task(done: true, subject: "Book travel"),
        ])
        #expect(ActionItemsFilter.default.status == .open)
        let columns = ActionBoardColumn.columns(from: ActionItemsView.boardSections([todo], filter: .default))
        #expect(columns.first { $0.kind == .done }?.tasks.map(\.subject) == ["Book travel"])
        #expect(columns.first { $0.kind == .todo }?.tasks.map(\.subject) == ["Ask Priya"])

        var searching = ActionItemsFilter.default
        searching.searchText = "Priya"
        let searched = ActionBoardColumn.columns(from: ActionItemsView.boardSections([todo], filter: searching))
        #expect(searched.first { $0.kind == .done }?.tasks.isEmpty == true)
        #expect(searched.first { $0.kind == .todo }?.tasks.map(\.subject) == ["Ask Priya"])

        let urgentOnly = ActionItemsFilter(kinds: [.urgent], status: .open, searchText: "")
        let chipped = ActionBoardColumn.columns(from: ActionItemsView.boardSections([todo], filter: urgentOnly))
        #expect(chipped.allSatisfy { $0.tasks.isEmpty })
    }

    /// A sorted profile caches the Board in the layout: that cache is built from every status too.
    @Test func theCachedBoardShowsEveryStatus() {
        let todo = SmokeFixtures.section(kind: .todo, tasks: [
            SmokeFixtures.task(subject: "Ask Priya"), SmokeFixtures.task(done: true, subject: "Book travel"),
        ])
        var display = ActionItemsDisplay()
        display.sort = .alphabetical
        let layout = ActionItemsLayout.make(
            document: [todo], filtered: ActionItemsView.listSections([todo], filter: .default),
            board: ActionItemsView.boardSections([todo], filter: .default), display: display)
        #expect(layout.boardColumns.first { $0.kind == .done }?.tasks.map(\.subject) == ["Book travel"])
        // The List keeps the Open filter.
        #expect(!layout.list.sections.flatMap(\.tasks).contains { $0.done })
    }

    /// The Board view hides the status chips (it shows every status); the List keeps them.
    @Test func theBoardStripHasNoStatusChips() async throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        func strip(_ view: ActionItemsViewMode) async -> [AccessibilityTree.Node] {
            var filter = ActionItemsFilter.default
            var mode = view
            return await AccessibilityTree.nodes(
                of: BriefingFilterStrip(filter: Binding(get: { filter }, set: { filter = $0 }),
                                        view: Binding(get: { mode }, set: { mode = $0 }))
                    .environmentObject(vault.state.displayProfileService),
                size: CGSize(width: 1280, height: 60))
        }
        let list = await strip(.list)
        let listDump = list.map(\.description).joined(separator: "\n")
        #expect(list.contains { $0.label == "Status" }, "list has no status chips:\n\(listDump)")
        let board = await strip(.board)
        let dump = board.map(\.description).joined(separator: "\n")
        #expect(!board.contains { $0.label == "Status" }, "status chips on the Board:\n\(dump)")
        for status in ["Open", "Snoozed"] {
            #expect(!board.contains { $0.label == status }, "\(status) chip on the Board:\n\(dump)")
        }
        #expect(!board.shows("Show: "), "status menu on the Board:\n\(dump)")
        // The section chips stay.
        #expect(board.contains { $0.label == "Urgent" }, "section chips gone:\n\(dump)")
    }
}
