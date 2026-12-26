import AppKit
import SwiftUI
import Testing
@testable import Scout

/// Fixture models for the component smoke tests. Anonymized per CLAUDE.md —
/// Alex / Priya / Sam, `PROJ-1234`, `example-org`, `acme-co.slack.com`.
@MainActor
enum SmokeFixtures {

    static let day = Date(timeIntervalSince1970: 1_781_600_000)

    static func task(
        done: Bool = false,
        subject: String = "[#IOTA] Reply to Priya",
        body: String = "She needs the RFC by Friday — **blocked** on `scoutctl`.",
        comments: [TaskComment] = [],
        deepLinks: [TaskDeepLink] = [],
        details: [TaskDetail] = [],
        snoozedUntil: Date? = nil,
        carriedInFrom: Date? = nil,
        plan: TaskPlan = .none
    ) -> ActionTask {
        ActionTask(
            id: UUID(), lineNumber: 4, done: done,
            subject: subject, plainSubject: subject, body: body,
            comments: comments, deepLinks: deepLinks, details: details,
            snoozedUntil: snoozedUntil, carriedInFrom: carriedInFrom, plan: plan)
    }

    static let plan: TaskPlan = {
        var plan = TaskPlan()
        plan.estimateMinutes = 45
        plan.rawMinutes = 30
        plan.kind = "deep"
        plan.block = PlannedBlock(date: "2026-06-15", start: "10:00", end: "10:45", eventID: nil)
        plan.actualMinutes = 60
        return plan
    }()

    static let comments: [TaskComment] = [
        TaskComment(author: "alex", timestamp: "2026-06-15 10:00 AM ET",
                    text: "Saw three alerts in ten minutes."),
        TaskComment(author: "priya", timestamp: "",
                    text: "Probably the queue drain we shipped — see [[projects/the-demo]]."),
    ]

    static let details: [TaskDetail] = [
        TaskDetail(depth: 0, text: "🗓️ Due Tuesday; **never** left Todo — see [[projects/the-demo]]."),
        TaskDetail(depth: 1, text: "Priya opens this tracker on Tuesday."),
        TaskDetail(depth: 0, text: "Run this\n```\nscoutctl digest --batch\n```"),
    ]

    static let deepLinks: [TaskDeepLink] = [
        .linear(id: "PROJ-1234"),
        .githubPR(repo: "example-org/app", number: 42,
                  rawURL: URL(string: "https://github.com/example-org/app/pull/42")!),
    ]

    static func section(
        kind: ActionSection.Kind = .urgent,
        tasks: [ActionTask]? = nil,
        bullets: [String] = [],
        tables: [ActionSection.Table] = [],
        collapsed: [ActionSection.CollapsedGroup] = []
    ) -> ActionSection {
        ActionSection(
            id: UUID(), emoji: "", title: kind.rawValue.capitalized,
            kind: kind,
            tasks: tasks ?? [task(), task(done: true, subject: "[#NTX] Land PROJ-1234")],
            bullets: bullets, tables: tables, subheads: [], collapsed: collapsed)
    }

    /// A `<details>` archive region — history the section renders behind a
    /// disclosure, never merged into live tasks/bullets.
    static func collapsedGroup() -> ActionSection.CollapsedGroup {
        ActionSection.CollapsedGroup(
            id: UUID(), summary: "Expand to work them",
            tasks: [task(subject: "[#7391K] An archived row")],
            bullets: ["An archived bullet."], tables: [])
    }

    static let meetingsTable = ActionSection.Table(
        headers: ["Time", "Who", "What"],
        rows: [["09:00", "Alex", "Standup"], ["14:00", "Priya", "RFC review"]])

    static func slot(
        key: String = "morning-briefing",
        type: SlotType = .briefing,
        firesAtLocal: String = "08:00"
    ) -> Slot {
        Slot(key: key, type: type, runner: "run-scout.sh", firesAtLocal: firesAtLocal,
             weekdays: ["Mon", "Tue", "Wed", "Thu", "Fri"], missedWindowHours: 4,
             onMiss: .fire, cooldownMinutes: 60, budgetUsd: 2.5,
             tz: "America/New_York", runtime: .local)
    }

    static let slots: [Slot] = [
        slot(key: "morning-briefing", type: .briefing, firesAtLocal: "08:00"),
        slot(key: "midday-consolidation", type: .consolidation, firesAtLocal: "12:30"),
        slot(key: "research", type: .research, firesAtLocal: "14:00"),
        slot(key: "dreaming-nightly", type: .dreaming, firesAtLocal: "22:15"),
        slot(key: "adhoc", type: .manual, firesAtLocal: "17:00"),
    ]

    static let commits: [Commit] = [
        Commit(id: "a1b2c3d4e5", shortSHA: "a1b2c3d", timestamp: day,
               subject: "briefing: refresh action items", filesChanged: 3,
               insertions: 42, deletions: 7),
        Commit(id: "f6g7h8i9j0", shortSHA: "f6g7h8i", timestamp: day,
               subject: "briefing: update knowledge base", filesChanged: 1,
               insertions: 5, deletions: 0),
    ]

    static let errors: [DetectedError] = [
        DetectedError(line: 12, pattern: "error", snippet: "ERROR: the tracing job timed out", kind: .error),
        DetectedError(line: 88, pattern: "traceback", snippet: "ValueError: bad slot", kind: .traceback, block: [
            "Traceback (most recent call last):",
            "  File \"/tmp/scout/cli.py\", line 10, in main",
            "    run()",
            "ValueError: bad slot",
        ]),
        DetectedError(line: 120, pattern: "429", snippet: "429 Too Many Requests", kind: .api),
    ]

    /// A List row for `task`, with no write path behind it unless `onOp` gives one.
    static func row(_ task: ActionTask, kind: ActionSection.Kind = .urgent,
                    density: ActionItemsDisplay.Density = .comfortable, fields: ActionItemsDisplay.Fields = .init(),
                    onOp: @escaping @MainActor (WriteOp) async throws -> Void = { _ in }) -> ActionItemRow {
        ActionItemRow(task: task, kind: kind, displayedDate: day, scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                      selection: nil, density: density, fields: fields, onOp: onOp, open: {})
    }

    /// The action item page for `task`, alone in a section of `kind`, on `day` with today being `day`.
    static func page(_ task: ActionTask, kind: ActionSection.Kind = .urgent,
                     scoutDirectory: URL = URL(fileURLWithPath: "/tmp/scout"),
                     onOp: @escaping @MainActor (WriteOp) async throws -> Void = { _ in }) -> ActionItemPage {
        ActionItemPage(
            task: task, section: section(kind: kind, tasks: [task]), displayedDate: day, today: day,
            scoutDirectory: scoutDirectory, actionItemsDirectory: scoutDirectory.appendingPathComponent("action-items"),
            crumbs: [], pager: nil, onOp: onOp, onBack: {}, onCrumb: { _ in }, onPage: { _ in },
            openNote: { _ in }, openCrossRef: { _ in }, openOnToday: {})
    }

    static func kbNode(name: String = "alex.md") -> KBNode {
        KBNode(kind: .file,
               url: URL(fileURLWithPath: "/tmp/knowledge-base/people/\(name)"),
               relativePath: "knowledge-base/people/\(name)",
               name: name, ext: "md", children: [])
    }
}

/// Renders the leaf views that live inside lazy containers — the ones a
/// whole-tab render never materialises. Each is driven with a populated
/// fixture and, where the view branches on state, once per branch.
@MainActor
@Suite("View smoke — components", .serialized)
struct ComponentSmokeTests {

    private let cardSize = CGSize(width: 900, height: 400)

    // MARK: - Action item rows

    @Test("an action item row renders across its states")
    func rowRendersEveryState() {
        let variants: [ActionTask] = [
            SmokeFixtures.task(),
            SmokeFixtures.task(done: true),
            SmokeFixtures.task(comments: SmokeFixtures.comments),
            SmokeFixtures.task(deepLinks: SmokeFixtures.deepLinks),
            SmokeFixtures.task(snoozedUntil: SmokeFixtures.day.addingTimeInterval(86_400)),
            SmokeFixtures.task(carriedInFrom: SmokeFixtures.day.addingTimeInterval(-86_400)),
            SmokeFixtures.task(body: ""),
            SmokeFixtures.task(body: "", details: SmokeFixtures.details),
            SmokeFixtures.task(details: SmokeFixtures.details),
            SmokeFixtures.task(plan: SmokeFixtures.plan),
            SmokeFixtures.task(done: true, plan: SmokeFixtures.plan),
        ]
        for task in variants {
            for kind in [ActionSection.Kind.urgent, .todo, .watching, .personal, .done] {
                ViewHost.render(SmokeFixtures.row(task, kind: kind), size: cardSize)
            }
        }
    }

    @Test("task details render at every depth")
    func taskDetailsRender() {
        ViewHost.render(TaskDetailsView(details: SmokeFixtures.details), size: cardSize)
        ViewHost.render(TaskDetailsView(details: []), size: cardSize)
    }

    @Test("the context note section renders with and without a note")
    func contextNoteSectionRenders() throws {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("ctx-\(UUID().uuidString)")
        let dir = vault.appendingPathComponent("action-items/context")
        try FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: vault) }
        try "---\ntag: DETX\n---\n\nWaiting on Priya.\n\n```\nscoutctl digest --batch\n```\n"
            .write(to: dir.appendingPathComponent("DETX.md"), atomically: true, encoding: .utf8)
        ViewHost.render(TaskContextNoteSection(tag: "DETX", scoutDirectory: vault), size: cardSize)
        ViewHost.render(TaskContextNoteSection(tag: "NESTX", scoutDirectory: vault), size: cardSize)
        ViewHost.render(TaskContextNoteSection(tag: nil, scoutDirectory: vault), size: cardSize)
    }

    @Test("an action item row renders compact and with every field flipped")
    func rowRendersDisplayOptions() {
        let task = SmokeFixtures.task(
            comments: SmokeFixtures.comments, deepLinks: SmokeFixtures.deepLinks,
            snoozedUntil: SmokeFixtures.day.addingTimeInterval(86_400))
        let flipped = ActionItemsDisplay.Fields(refs: false, snooze: false, comments: true)
        for (density, fields) in [(ActionItemsDisplay.Density.compact, ActionItemsDisplay.Fields()),
                                  (.comfortable, flipped), (.compact, flipped)] {
            for kind in [ActionSection.Kind.urgent, .todo] {
                ViewHost.render(SmokeFixtures.row(task, kind: kind, density: density, fields: fields),
                                size: cardSize)
            }
        }
    }

    @Test("the View menu and the Settings section render")
    func displayControlsRender() throws {
        let vault = FileManager.default.temporaryDirectory.appendingPathComponent("controls-\(UUID().uuidString)")
        try FileManager.default.createDirectory(at: vault, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: vault) }
        let service = DisplayProfileService(scoutDirectory: vault, fileEvents: InjectableFS())
        for mode in [ActionItemsViewMode.list, .board] {
            ViewHost.render(
                ActionItemsDisplayMenu(mode: mode).environmentObject(service),
                size: CGSize(width: 300, height: 60))
        }
        try Data("{ broken".utf8).write(to: service.fileURL)
        service.reload()
        ViewHost.render(
            ActionItemsDisplaySection().environmentObject(service),
            size: CGSize(width: 720, height: 700))
    }

    @Test("a section renders for every kind")
    func sectionRendersEveryKind() {
        for kind in [ActionSection.Kind.urgent, .todo, .watching, .personal,
                     .focus, .meetings, .done, .digest, .neutral] {
            ViewHost.render(
                SectionView(
                    section: SmokeFixtures.section(kind: kind),
                    displayedDate: SmokeFixtures.day,
                    scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                    selection: nil,
                    window: TaskWindow(), onShowMore: {},
                    onOp: { _ in }),
                size: cardSize)
        }
    }

    @Test("a section longer than a page renders its window and the show-more row")
    func sectionRendersWindowedLongList() {
        let tasks = (0..<(TaskWindow.pageSize * 2 + 3)).map {
            SmokeFixtures.task(subject: "[#IOTA] Follow up with Sam \($0)")
        }
        var revealed = TaskWindow()
        revealed.showMore()
        for window in [TaskWindow(), revealed] {
            ViewHost.render(
                SectionView(
                    section: SmokeFixtures.section(kind: .todo, tasks: tasks,
                                                   collapsed: [SmokeFixtures.collapsedGroup()]),
                    displayedDate: SmokeFixtures.day,
                    scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                    selection: nil,
                    window: window, onShowMore: {},
                    onOp: { _ in }),
                size: cardSize)
        }
        ViewHost.render(
            BoardView(sections: [SmokeFixtures.section(kind: .todo, tasks: tasks)],
                      scoutDirectory: URL(fileURLWithPath: "/tmp/scout")),
            size: cardSize)
    }

    @Test("a section renders bullets and tables")
    func sectionRendersBulletsAndTables() {
        ViewHost.render(
            SectionView(
                section: SmokeFixtures.section(
                    kind: .digest, tasks: [],
                    bullets: ["A digest line with a [link](https://example.com).",
                              "Another **bold** line."]),
                displayedDate: SmokeFixtures.day,
                scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                selection: nil,
                window: TaskWindow(), onShowMore: {},
                onOp: { _ in }),
            size: cardSize)

        ViewHost.render(
            SectionView(
                section: SmokeFixtures.section(
                    kind: .meetings, tasks: [], tables: [SmokeFixtures.meetingsTable]),
                displayedDate: SmokeFixtures.day,
                scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                selection: nil,
                window: TaskWindow(), onShowMore: {},
                onOp: { _ in }),
            size: cardSize)
    }

    @Test("task actions render")
    func taskActionsRender() {
        // Open and done action items, both today and on an earlier day.
        for done in [false, true] {
            for writeControls in [true, false] {
                ViewHost.render(
                    TaskActionsView(
                        task: SmokeFixtures.task(done: done), kind: done ? .done : .urgent,
                        displayedDate: SmokeFixtures.day,
                        scoutDirectory: URL(fileURLWithPath: "/tmp/scout"),
                        onOp: { _ in }, snoozeShown: .constant(false),
                        writeControls: writeControls),
                    size: CGSize(width: 900, height: 120))
            }
        }
    }

    @Test("the comment list renders with and without handlers")
    func commentListRenders() {
        ViewHost.render(
            CommentListView(comments: SmokeFixtures.comments),
            size: CGSize(width: 700, height: 300))
        ViewHost.render(
            CommentListView(comments: SmokeFixtures.comments,
                            onEdit: { _, _ in { true } }, onDelete: { _ in { true } }),
            size: CGSize(width: 700, height: 300))
        ViewHost.render(CommentListView(comments: []), size: CGSize(width: 700, height: 80))
    }

    @Test("the comment composer renders")
    func commentComposerRenders() {
        ViewHost.render(
            CommentComposerView(task: SmokeFixtures.task(), displayedDate: SmokeFixtures.day) { _ in true },
            size: CGSize(width: 700, height: 80))
    }

    @Test("an editorial action button renders in every style")
    func editorialActionButtonRenders() {
        ViewHost.render(
            HStack {
                EditorialActionButton("Send", style: .primary, keyboardShortcut: AppShortcut.commit) {}
                EditorialActionButton("Cancel") {}
                EditorialActionButton("Add comment", systemImage: "text.bubble") {}
                EditorialActionButton("Send", style: .primary) {}
                    .disabled(true)
            },
            size: CGSize(width: 600, height: 60))
    }

    @Test("the snooze popover renders")
    func snoozePopoverRenders() {
        ViewHost.render(
            SnoozePopoverView(sourceDate: SmokeFixtures.day, onCommit: { _ in }, onCancel: {}),
            size: CGSize(width: 320, height: 420))
    }

    // MARK: - Schedules

    @Test("the slot edit form renders for an existing slot and a new draft")
    func slotEditFormRenders() {
        for isNew in [false, true] {
            ViewHost.render(
                SlotEditForm(
                    liveSlot: SmokeFixtures.slot(), isNewDraft: isNew,
                    onSave: { _, _ in }, onDelete: {},
                    onRevertNewDraft: isNew ? {} : nil),
                size: CGSize(width: 520, height: 900))
        }
    }

    @Test("the slot edit form renders for every slot type")
    func slotEditFormRendersEverySlotType() {
        for type in [SlotType.briefing, .consolidation, .dreaming, .research, .manual] {
            ViewHost.render(
                SlotEditForm(
                    liveSlot: SmokeFixtures.slot(type: type), isNewDraft: false,
                    onSave: { _, _ in }, onDelete: {},
                    onRevertNewDraft: nil),
                size: CGSize(width: 520, height: 900))
        }
    }

    @Test("a board card with onOpen offers to open its action item")
    func boardCardOpensItsActionItem() async {
        let task = SmokeFixtures.task(subject: "Reply to Priya")
        let label = "Open action item: Reply to Priya"
        let opening = await AccessibilityTree.nodes(of: BoardCardView(
            task: task, kind: .todo, scoutDirectory: URL(fileURLWithPath: "/tmp/scout"), onOpen: {}))
        #expect(opening.contains { $0.role == "AXButton" && $0.label == label },
                "\(opening.map(\.description).joined(separator: "\n"))")
        let plain = await AccessibilityTree.nodes(of: BoardCardView(
            task: task, kind: .todo, scoutDirectory: URL(fileURLWithPath: "/tmp/scout")))
        #expect(!plain.contains { $0.label == label })
        #expect(plain.contains { $0.label == "Reply to Priya" || $0.value == "Reply to Priya" },
                "the card without onOpen lost its title:\n\(plain.map(\.description).joined(separator: "\n"))")
    }

    @Test("the prompt box renders at the default and a row's inset")
    func promptBoxInsets() async {
        for inset: CGFloat in [20, 14] {
            let nodes = await AccessibilityTree.nodes(of: PromptBox(
                context: { "ctx" }, session: nil, scoutDirectory: URL(fileURLWithPath: "/tmp"),
                isOpen: .constant(true), leadingInset: inset))
            #expect(nodes.contains { $0.label == "Send" })
        }
    }

    @Test("a Markdown body draws a table's header and cells")
    func markdownBodyDrawsATable() async {
        let blocks = MarkdownBodyBlock.blocks(from:
            "| Decision | Owner |\n|---|---|\n| Keep the current supplier | Alex |\n| Ask [[people/priya|Priya]] | Sam |")
        let nodes = await AccessibilityTree.nodes(of: MarkdownBodyView(blocks: blocks).frame(width: 600))
        let dump = nodes.map(\.description).joined(separator: "\n")
        let texts = nodes.map { $0.label + " " + $0.value }
        // No pipe syntax reaches the screen.
        #expect(!texts.contains { $0.contains("|---") || $0.contains("| Decision") }, "\(dump)")
        // Each cell is its own element, the header cells carry the header trait, and a row reads in order.
        func index(_ word: String) -> Int? { texts.firstIndex { $0.localizedCaseInsensitiveContains(word) } }
        let decision = index("Decision"), owner = index("Owner"), keep = index("Keep the current supplier"), alex = index("Alex")
        #expect(decision != nil && owner != nil && keep != nil && alex != nil, "\(dump)")
        #expect(Set([decision, owner, keep, alex].compactMap { $0 }).count == 4, "cells share an element:\n\(dump)")
        #expect(nodes.filter { $0.role == "AXHeading" }.count == 2, "\(dump)")
        if let keep, let alex { #expect(keep < alex, "\(dump)") }
        #expect(texts.contains { $0.contains("Priya") } && texts.contains { $0.contains("Sam") }, "\(dump)")
    }

    @Test("a table's header cells render inline Markdown and read as typed")
    func tableHeaderReadsAsAuthored() async {
        let blocks = MarkdownBodyBlock.blocks(from: "| **Owner** | `Due` |\n|---|---|\n| Alex | Friday |")
        let nodes = await AccessibilityTree.nodes(of: MarkdownBodyView(blocks: blocks).frame(width: 600))
        let headings = nodes.filter { $0.role == "AXHeading" }.map(\.label)
        #expect(headings == ["Owner", "Due"], "\(nodes.map(\.description).joined(separator: "\n"))")
    }

    private static let threeColumnTable = MarkdownBodyBlock.blocks(from: """
        | Decision | Rationale | Owner |
        |---|---|---|
        | Keep the current supplier for another quarter | The renewal terms are better than any quote we collected in the spring review | Alex and Priya |
        | Move the review to Thursday | Two people are away on the usual day and the numbers are not final before then | Sam |
        """)

    /// The horizontal extent of the cells of a table hosted in a column `width` wide.
    private func tableExtent(_ blocks: [MarkdownBodyBlock], width: CGFloat) async -> (extent: CGFloat, dump: String) {
        let nodes = await AccessibilityTree.nodes(of: MarkdownBodyView(blocks: blocks).frame(width: width),
                                                  size: CGSize(width: width, height: 700))
        let cells = nodes.filter { ($0.role == "AXStaticText" || $0.role == "AXHeading") && $0.frame.width > 0 }
        let extent = (cells.map(\.frame.maxX).max() ?? 0) - (cells.map(\.frame.minX).min() ?? 0)
        return (extent, nodes.map(\.description).joined(separator: "\n"))
    }

    @Test("a table whose columns can wrap lays out inside a 420 pt column")
    func tableWrapsToItsColumn() async {
        let (extent, dump) = await tableExtent(Self.threeColumnTable, width: 420)
        #expect(extent > 0 && extent <= 420, "extent \(extent):\n\(dump)")
    }

    @Test("a table with a word that cannot wrap scrolls and still draws every cell")
    func tableWithAnUnbreakableWordScrolls() async {
        let word = String(repeating: "w", count: 80)
        let blocks = MarkdownBodyBlock.blocks(from: "| One | Two |\n|---|---|\n| \(word) | b |")
        let (extent, dump) = await tableExtent(blocks, width: 200)
        #expect(extent > 200, "extent \(extent):\n\(dump)")
        #expect(dump.contains(word), "\(dump)")
    }

    @Test("a 200-row table measures each cell a bounded number of times per pass")
    func tableMeasuresEachCellOnce() async {
        let rows = (1...200).map { "| Row \($0) | The reason for row \($0) runs on a little | Alex |" }
        let blocks = MarkdownBodyBlock.blocks(from: "| A | B | C |\n|---|---|---|\n" + rows.joined(separator: "\n"))
        // The counter is this test's own, so tests running beside it do not add to it.
        let counter = TableMeasureCounter()
        _ = await AccessibilityTree.nodes(of: MarkdownBodyView(blocks: blocks).environment(\.tableMeasureCounter, counter)
            .frame(width: 600), size: CGSize(width: 600, height: 700))
        let cells = 3 * 201
        // A few passes per cell, never one per row per cell: this Mac measures about 4 times, CI's runner 6.
        #expect(counter.count <= cells * 8, "\(counter.count) measurements for \(cells) cells")
    }

    @Test("a table that fits its column sits in a disabled scroll view, one that overflows in an enabled one")
    func tableScrollsOnlyWhenItOverflows() async {
        let fits = await AccessibilityTree.nodes(of: MarkdownBodyView(blocks: Self.threeColumnTable).frame(width: 600),
                                                 size: CGSize(width: 600, height: 700))
        #expect(fits.contains { $0.identifier == "markdown-table-fits" }, "\(fits.map(\.description).joined(separator: "\n"))")
        #expect(!fits.contains { $0.identifier == "markdown-table-scrolls" })
        let word = String(repeating: "w", count: 80)
        let wide = MarkdownBodyBlock.blocks(from: "| One | Two |\n|---|---|\n| \(word) | b |")
        let over = await AccessibilityTree.nodes(of: MarkdownBodyView(blocks: wide).frame(width: 200),
                                                 size: CGSize(width: 200, height: 700))
        #expect(over.contains { $0.identifier == "markdown-table-scrolls" }, "\(over.map(\.description).joined(separator: "\n"))")
        #expect(!over.contains { $0.identifier == "markdown-table-fits" })
    }

    @Test("each cell's text is one accessibility element, not two")
    func cellTextIsOneElement() async {
        let word = String(repeating: "w", count: 30)
        let blocks = MarkdownBodyBlock.blocks(from: "| One | Two |\n|---|---|\n| Keep the current supplier \(word) | Alex |")
        let nodes = await AccessibilityTree.nodes(of: MarkdownBodyView(blocks: blocks).frame(width: 600))
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.filter { ($0.label + " " + $0.value).contains("Keep the current supplier") }.count == 1, "\(dump)")
        #expect(nodes.filter { ($0.label + " " + $0.value).contains(word) }.count == 1, "\(dump)")
    }

    @Test("a table's rows are measured again when the reading style changes")
    func tableRemeasuresWhenTheReadingStyleChanges() async throws {
        let blocks = MarkdownBodyBlock.blocks(from: "| One | Two |\n|---|---|\n| Keep the current supplier for another quarter | Alex |")
        func rootView(_ reading: MarkdownBodyView.Reading) -> some View {
            MarkdownBodyView(blocks: blocks, reading: reading).frame(width: 300)
        }
        let host = NSHostingView(rootView: rootView(.standard))
        host.frame = CGRect(x: 0, y: 0, width: 300, height: 700)
        let window = NSWindow(contentRect: host.frame, styleMask: [.titled], backing: .buffered, defer: false)
        window.isReleasedWhenClosed = false
        window.contentView = host
        defer { window.contentView = nil }
        func cellHeight() async -> CGFloat? {
            await AccessibilityTree.nodes(in: host).first { $0.value.contains("Keep the current") }?.frame.height
        }
        let standard = try #require(await cellHeight())
        host.rootView = rootView(.page)
        let page = try #require(await cellHeight())
        #expect(page > standard, "standard \(standard), page \(page)")
    }

    @Test("the layout's cache key follows the text size and the reading style")
    func tableLayoutKeyFollowsSizeAndReading() {
        let key = MarkdownTableView.layoutKey
        #expect(key(1, .standard) != key(1.25, .standard))
        #expect(key(1, .standard) != key(1, .page))
        #expect(key(1, .page) == key(1, .page))
    }
}
