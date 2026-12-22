import SwiftUI
import Testing
@testable import Scout

@MainActor
@Suite("Action Items board", .serialized)
struct BoardViewTests {
    private typealias F = BoardFixture

    // MARK: - Cards

    @Test("a card shows one date: snoozed until, else planned, else carried since")
    func dateLine() throws {
        let day = SmokeFixtures.day
        let label = TaskCardView.dateShort(day)
        let fields = ActionItemsDisplay.Fields()
        let plan = TaskPlan(estimateMinutes: 45)

        #expect(BoardCardView.dateLine(F.task("a"), fields: fields) == nil)
        #expect(BoardCardView.dateLine(F.task("a", carried: day), fields: fields) == .carried("carried \(label)"))
        #expect(BoardCardView.dateLine(F.task("a", carried: day, plan: plan), fields: fields) == .planned("45m"))
        let snoozed = F.task("a", snoozedUntil: day, carried: day, plan: plan)
        #expect(BoardCardView.dateLine(snoozed, fields: fields) == .snoozed("until \(label)"))
        #expect(BoardCardView.dateLine(F.task("a", done: true, carried: day), fields: fields) == .carried("carried \(label)"))

        // What Settings hides on a List row is hidden here too.
        var hidden = fields
        hidden.snooze = false
        hidden.plan = false
        #expect(BoardCardView.dateLine(snoozed, fields: hidden) == .carried("carried \(label)"))
        #expect(BoardCardView.dateLine(F.task("a", plan: plan), fields: hidden) == nil)
    }

    @Test("a card's references are the List's chips, and follow the same settings")
    func chips() {
        let links: [TaskDeepLink] = [
            .linear(id: "PROJ-1234"), .entity(path: "people/alex", label: nil), .crossRef(tag: "IOTA"),
        ]
        let task = F.task("a", carried: SmokeFixtures.day, links: links, comments: SmokeFixtures.comments)
        let all = BoardCardView.chips(for: task, fields: .init(refs: true, comments: true))
        #expect(all.map(\.glyph) == [.linear, .entity, .crossRef, .comments])
        #expect(Array(all.dropLast()) == TaskChip.chips(for: task))
        #expect(BoardCardView.chips(for: task, fields: .init(refs: false, comments: false)).isEmpty)
    }

    // MARK: - Widths

    /// The widest board there is: every column filled, Personal there, Done open.
    private static func fullBoard(in vault: BigVault) throws -> [ActionBoardColumn] {
        guard case .loaded(let doc) = vault.state.actionItemsDocumentService.state else {
            Issue.record("action items didn't load")
            return []
        }
        let columns = ActionBoardColumn.board(from: doc.sections)
        #expect(columns.map(\.kind) == [.urgent, .todo, .watching, .personal, .done])
        #expect(columns.allSatisfy { !$0.tasks.isEmpty })
        return columns
    }

    @Test("five open columns of long titles fit the page at every window size, so nothing scrolls sideways")
    func fitsEveryWidth() async throws {
        let vault = try await PageLayoutTests.loadedVault(); defer { vault.tearDown() }
        let columns = try Self.fullBoard(in: vault)
        for doneCollapsed in [true, false] {
            let board = BoardView(columns: columns, doneCollapsed: doneCollapsed, windows: .constant([:]), openItem: { _ in })
            let needed = LayoutHarness.minimumWidth(of: board, height: 4000)
            for window in LayoutSize.windowWidths {
                let available = LayoutSize.pageWidth(window: window) - 2 * 28
                #expect(needed <= available, "the board needs \(needed) pt; it gets \(available) pt at \(window) pt")
                ViewHost.render(board, size: CGSize(width: available, height: 900))
            }
        }
    }

    @Test("the Board page fits the page width at the minimum window")
    func pageFitsAtMinimumWindow() async throws {
        let vault = try await PageLayoutTests.loadedVault(); defer { vault.tearDown() }
        vault.state.displayProfileService.currentView = .board
        let needed = LayoutHarness.minimumWidth(of: PageLayoutTests.page(.actionItems, in: vault),
                                                height: LayoutSize.minimumPageHeight)
        #expect(needed <= LayoutSize.pageWidth(window: LayoutSize.windowWidths[0]))
    }

    /// Also the review shots, when `SCOUT_LAYOUT_SNAPSHOTS` is set (`LayoutHarness`).
    @Test("the Board renders in the whole window at every size, and with Done open")
    func rendersAtEverySize() async throws {
        let vault = try await PageLayoutTests.loadedVault(); defer { vault.tearDown() }
        vault.state.displayProfileService.currentView = .board
        for width in LayoutSize.windowWidths {
            let size = CGSize(width: width, height: 900)
            ViewHost.render(PageLayoutTests.window(.actionItems, in: vault), size: size)
            LayoutHarness.snapshot(PageLayoutTests.window(.actionItems, in: vault), size: size, name: "window-board")
        }
        // Held at the top: the board is taller than the shot.
        let open = BoardView(columns: try Self.fullBoard(in: vault), doneCollapsed: false, windows: .constant([:]), openItem: { _ in })
            .padding(28).frame(height: 900, alignment: .top).background(DS.Paper.base)
        for width in LayoutSize.windowWidths {
            LayoutHarness.snapshot(open, size: CGSize(width: LayoutSize.pageWidth(window: width), height: 900), name: "board-done-open")
        }
        // Done with open sub-tasks, folded and open.
        let some = ActionBoardColumn.columns(from: [
            F.section(.todo, [F.task("Draft the rollout note")]),
            F.section(.done, [F.task("Shipped the demo", done: true), F.task("Tell Priya", indent: 1), F.task("Book the room", indent: 1)]),
        ])
        for folded in [true, false] {
            LayoutHarness.snapshot(
                BoardView(columns: some, doneCollapsed: folded, windows: .constant([:]), openItem: { _ in })
                    .padding(28).frame(height: 400, alignment: .top).background(DS.Paper.base),
                size: CGSize(width: 900, height: 400), name: "board-done-subtasks-\(folded ? "folded" : "open")")
        }
    }

    // MARK: - A long backlog

    @Test("a column of 1,000 items builds one page of cards, not all of them")
    func longBacklogIsWindowed() {
        func height(_ count: Int) -> CGFloat {
            let tasks = (0..<count).map { _ in F.task("Follow up with Priya") }
            let columns = ActionBoardColumn.columns(from: [F.section(.todo, tasks)])
            return LayoutHarness.height(of: BoardView(columns: columns, windows: .constant([:])), width: 1000)
        }
        let page = height(TaskWindow.pageSize)
        // The same cards, plus the "Show more" line under them.
        #expect(height(1000) > page)
        #expect(height(1000) < page + 60)
    }

    @Test("a search opens the Done column, so its matches are not folded away")
    func searchOpensDone() {
        let columns = ActionBoardColumn.columns(from: [F.section(.done, (0..<12).map { F.task("Shipped \($0)", done: true) })])
        func height(searching: Bool, collapsed: Bool) -> CGFloat {
            LayoutHarness.height(of: BoardView(columns: columns, doneCollapsed: collapsed, isSearching: searching,
                                               windows: .constant([:])), width: 1000)
        }
        #expect(height(searching: true, collapsed: true) == height(searching: false, collapsed: false))
        #expect(height(searching: true, collapsed: true) > height(searching: false, collapsed: true))
    }

    // MARK: - The page

    /// A vault whose list is today's: the page loads today when it opens.
    private static func vaultForToday() throws -> SmokeVault {
        let vault = try SmokeVault()
        let url = vault.state.actionItemsDocumentService.url(for: ActionItemsDay.today())
        try """
            # Today

            ## 🔴 Urgent
            - [ ] [#IOTA] Reply to Priya about the demo

            ## 🟡 To Do
            - [ ] [#NTX] Draft the rollout note
            """.write(to: url, atomically: true, encoding: .utf8)
        return vault
    }

    private static func page(in vault: SmokeVault) -> some View {
        ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                        actionItemsDirectory: vault.state.actionItemsDirectory)
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(vault.state.actionItemsWriterBox)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
    }

    @Test("the page draws the view the profile names; \"topics\" draws the List",
          arguments: [ActionItemsViewMode.list, .board, .topics])
    func pageFollowsTheView(_ mode: ActionItemsViewMode) async throws {
        let vault = try Self.vaultForToday(); defer { vault.tearDown() }
        vault.state.displayProfileService.update { $0.defaultView = mode }
        // Loaded first, so the first read of the tree finds the page drawn.
        await vault.state.actionItemsDocumentService.load(date: ActionItemsDay.today())
        let nodes = await AccessibilityTree.nodes(of: Self.page(in: vault), size: CGSize(width: 1000, height: 800))

        let opensCards = nodes.contains { $0.label.hasPrefix("Open action item: ") }
        #expect(opensCards == (mode == .board), "\(mode): \(nodes)")
        let selected = nodes.filter { $0.isSelected && ["List", "Board"].contains($0.label) }.map(\.label)
        #expect(selected == [mode == .board ? "Board" : "List"])
    }

    @Test("the details panel draws the List's opened card, for an open item and a finished one")
    func detailsPanelRenders() async throws {
        for done in [false, true] {
            let task = F.task("Reply to Priya", done: done, tag: "IOTA", comments: SmokeFixtures.comments)
            let columns = ActionBoardColumn.columns(from: [F.section(.urgent, [task, F.task("Find the file", indent: 1)])])
            let column = try #require(columns.first { $0.tasks.contains { $0.id == task.id } })
            let sheet = BoardItemSheet(
                item: OpenBoardItem(task: task, column: column), displayedDate: SmokeFixtures.day,
                scoutDirectory: URL(fileURLWithPath: "/tmp/scout"), fields: .init(), onClose: {}, onOp: { _, _ in })
            let nodes = await AccessibilityTree.nodes(of: sheet, size: CGSize(width: BoardItemSheet.width, height: 640))
            let buttons = Set(nodes.map(\.label))
            #expect(buttons.contains("Close"))
            #expect(buttons.contains(done ? "Reopen" : "Snooze"), "\(nodes)")
            // The card is all the panel holds, so it has no arrow to fold it.
            #expect(!buttons.contains("Action item details"))
        }
    }
}
