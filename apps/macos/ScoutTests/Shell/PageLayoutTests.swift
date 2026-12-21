import AppKit
import SwiftUI
import Testing
@testable import Scout

/// Every page at the window sizes people actually use (UI audit card C6),
/// against `BigVault`: paragraph-length titles, long note and connector
/// names, ~150 sessions.
///
/// The gate is width: each page, and each header or filter row the audit
/// found clipping, must lay out within the width it gets at the minimum
/// window (`MainWindowSize`, 1070 pt), so nothing is pushed off an edge at
/// that size, 1100, 1280 or 1600 pt. Run with `TEST_RUNNER_SCOUT_LAYOUT_SNAPSHOTS=<dir>` to also write
/// a PNG of the whole window per page, size and appearance for review.
@MainActor
@Suite("Layout — pages at real window sizes", .serialized)
struct PageLayoutTests {

    /// Each page as `MainWindowView` builds it.
    static func page(_ item: SidebarItem, in vault: BigVault) -> AnyView {
        let state = vault.state
        let view: AnyView
        switch item {
        case .controlCenter:
            view = AnyView(ControlCenterView())
        case .health:
            view = AnyView(HealthView(logsDirectory: state.scoutDirectory.appendingPathComponent(".scout-logs"))
                .environmentObject(state.runLedgerService)
                .environmentObject(state.engineHealth))
        case .sessions:
            view = AnyView(SessionsView().environmentObject(state.sessionIndexService))
        case .actionItems:
            view = AnyView(ActionItemsView(scoutDirectory: state.scoutDirectory,
                                           actionItemsDirectory: state.actionItemsDirectory)
                .environmentObject(state.actionItemsDocumentService)
                .environmentObject(state.actionItemsWriterBox)
                .environmentObject(state.actionItemsEnvState)
                .environmentObject(state.displayProfileService)
                .environmentObject(state.knowledgeBaseService))
        case .questions:
            view = AnyView(QuestionsView(scoutDirectory: state.scoutDirectory, write: { _, _ in .success(QuestionWrite(change: nil, commitFailed: nil)) })
                .environmentObject(state.questionsService))
        case .meetings:
            view = AnyView(MeetingsView(scoutDirectory: state.scoutDirectory, homeRequest: 0)
                .environmentObject(state.knowledgeBaseService)
                .environmentObject(state.knowledgeBaseWriterBox))
        case .schedules:
            view = AnyView(SchedulesView()
                .environmentObject(state.scheduleEditService)
                .environmentObject(state.modelSettingsService))
        case .changes:
            view = AnyView(ChangesView()
                .environmentObject(state.changesService)
                .environmentObject(state.changesDecisions))
        case .lab:
            view = AnyView(LabListView()
                .environmentObject(state.labService)
                .environment(\.openKBNote, StableAction { [state] in state.requestOpenKBNote($0) }))
        case .knowledgeBase:
            view = AnyView(KnowledgeBaseView()
                .environmentObject(state.knowledgeBaseService)
                .environmentObject(state.knowledgeBaseWriterBox))
        }
        return AnyView(view
            .environmentObject(state)
            .environmentObject(state.vaultUndo)
            .environmentObject(vault.updates))
    }

    /// A loaded `BigVault`, checked: a page that silently failed to load
    /// renders its empty state, which fits any width and proves nothing.
    static func loadedVault() async throws -> BigVault {
        let vault = try BigVault()
        await vault.load()
        let state = vault.state
        guard case .loaded(let doc) = state.actionItemsDocumentService.state else {
            Issue.record("action items didn't load: \(state.actionItemsDocumentService.state)")
            return vault
        }
        #expect(doc.sections.flatMap(\.tasks).count >= 100)
        #expect(!state.knowledgeBaseService.tree.isEmpty)
        #expect((state.sessionIndexService.index?.sessions.count ?? 0) >= 100)
        #expect(state.labService.list?.threads.isEmpty == false)
        #expect(!state.scheduleEditService.slots.isEmpty)
        #expect(!state.sessionLogService.runs.isEmpty)
        return vault
    }

    static func window(_ item: SidebarItem, in vault: BigVault) -> some View {
        MainWindowView(initialSelection: item)
            .environmentObject(vault.state)
            .environmentObject(vault.updates)
    }

    @Test("every page fits the page width at the minimum window", arguments: SidebarItem.allCases)
    func pageFitsAtMinimumWindow(_ item: SidebarItem) async throws {
        let vault = try await Self.loadedVault(); defer { vault.tearDown() }
        let available = LayoutSize.pageWidth(window: LayoutSize.windowWidths[0])
        let needed = LayoutHarness.minimumWidth(of: Self.page(item, in: vault), height: LayoutSize.minimumPageHeight)
        #expect(needed <= available,
                "\(item) needs \(needed) pt; it gets \(available) pt at a \(LayoutSize.windowWidths[0]) pt window")
    }

    @Test("the Changes page fits the page width at the minimum window with a loaded digest")
    func changesPageFitsWhenLoaded() async throws {
        let service = try await LoadedChangesService.make()
        guard case .loaded = service.state else { Issue.record("fixtures did not load: \(service.state)"); return }
        let page = ChangesView()
            .environmentObject(service)
            .environmentObject(LoadedChangesService.decisions())
        let available = LayoutSize.pageWidth(window: LayoutSize.windowWidths[0])
        let needed = LayoutHarness.minimumWidth(of: page, height: LayoutSize.minimumPageHeight)
        #expect(needed <= available, "Changes needs \(needed) pt; it gets \(available) pt at the minimum window")
        for width in LayoutSize.windowWidths {
            ViewHost.render(page, size: CGSize(width: width, height: LayoutSize.minimumWindowHeight))
        }
    }

    // MARK: - Action Items filter row

    @Test("the Action Items filter row fits beside its controls at every width")
    func actionItemsFilterRowFits() {
        var filter = ActionItemsFilter(kinds: [.urgent, .watching, .personal], status: .snoozed, searchText: "")
        let binding = Binding(get: { filter }, set: { filter = $0 })
        let minimum = LayoutHarness.minimumWidth(of: FilterChipsView(filter: binding), height: 40)
        // The view switch, View menu and Select beside it, plus the row's
        // padding: what the filters can never have.
        let besideIt: CGFloat = 400
        for window in LayoutSize.windowWidths {
            let available = LayoutSize.pageWidth(window: window) - besideIt
            #expect(minimum <= available, "filters need \(minimum) pt; \(available) pt left at a \(window) pt window")
        }
    }

    @Test("the compact menus name what is chosen")
    func filterMenuTitles() {
        #expect(FilterChipsView.kindMenuTitle(for: []) == "Sections: All")
        #expect(FilterChipsView.kindMenuTitle(for: [.watching]) == "Sections: Watching")
        // Listed in chip order, not set order.
        #expect(FilterChipsView.kindMenuTitle(for: [.personal, .urgent, .todo]) == "Sections: Urgent + 2")
        #expect(FilterChipsView.statusTitle(.snoozed) == "Snoozed")
    }

    /// UI audit T4: "Done" was both a status filter and a section chip. The status owns the word.
    @Test("Done names one control: the status filter, not a section chip too")
    func doneIsOnlyAStatus() {
        #expect(ActionItemsFilter.Status.allCases.map(FilterChipsView.statusTitle).contains("Done"))
        #expect(!FilterChipsView.kindOptions.map(\.label).contains("Done"))
        #expect(!FilterChipsView.kindOptions.map(\.kind).contains(.done))
    }

    // MARK: - Daily Briefing rail

    /// A day with meetings and a digest, as the page reads it.
    static let briefingDay = """
        # Action Items — Wednesday, December 9, 2026

        ## 🟡 To Do
        - [ ] [#XI7391] Review the tracing job for Priya

        ## 📅 Meetings
        | Time | Meeting | Prep | Status |
        |------|---------|------|--------|
        | 09:00 | Planning with Alex | [[platform-standup/2026-12-09]] | confirmed |
        | 14:00 | Review with Sam |  | tentative |

        ## 📋 Scout Digest — Dec 9 (14:05)

        **Scout ran 2 sessions today** (briefing, consolidation). Here is what needs your attention:

        ### Files to Review
        - **[[projects/the-demo]]** — Alex moved the PROJ-1234 launch

        """

    /// The Daily Briefing hosted at `width`, on a temp vault holding `day` as today's file.
    /// `until`: read the live page until it holds (for cards filled in after the first layout), not once.
    static func briefingNodes(width: CGFloat, day: String = briefingDay,
                              until condition: (([AccessibilityTree.Node]) -> Bool)? = nil) async throws
        -> [AccessibilityTree.Node] {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        let today = ActionItemsDay.today()
        try day.write(to: vault.state.actionItemsDirectory
            .appendingPathComponent("action-items-\(ActionItemsDay.stem(for: today)).md"),
                              atomically: true, encoding: .utf8)
        await vault.state.actionItemsDocumentService.load(date: today)
        let page = ActionItemsView(scoutDirectory: vault.state.scoutDirectory,
                                   actionItemsDirectory: vault.state.actionItemsDirectory,
                                   startingOn: today)
            .environmentObject(vault.state.actionItemsDocumentService)
            .environmentObject(vault.state.actionItemsWriterBox)
            .environmentObject(vault.state.actionItemsEnvState)
            .environmentObject(vault.state.displayProfileService)
            .environmentObject(vault.state.vaultUndo)
            .environmentObject(vault.state.knowledgeBaseService)
            .environment(\.locale, Locale(identifier: "en_US"))
        let size = CGSize(width: width, height: 860)
        guard let condition else { return await AccessibilityTree.nodes(of: page, size: size) }
        let tree = await LiveAccessibilityTree(page, size: size)
        defer { tree.close() }
        return await tree.nodes(until: condition, timeout: .seconds(10))
    }

    /// Wide enough for both: the meetings and digest cards sit in their own column beside the list.
    @Test func railBesideTheListAtFullWidth() async throws {
        let nodes = try await Self.briefingNodes(width: 1280)
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.element("briefing-rail-beside") != nil, "rail not beside the list:\n\(dump)")
        #expect(nodes.element("briefing-rail-below") == nil, "rail also below the list:\n\(dump)")
        #expect(nodes.shows("Meetings today"), "meetings card missing:\n\(dump)")
        #expect(nodes.shows("What Scout did"), "digest card missing:\n\(dump)")
        #expect(nodes.shows("Needs your attention"), "files missing:\n\(dump)")
        #expect(nodes.contains { $0.label == "Planning with Alex, 09:00, open the meeting" }, "meeting row missing:\n\(dump)")
        #expect(nodes.shows("No prep file"), "row without prep missing:\n\(dump)")
        // Only in the cards: the list draws no Meetings or Scout Digest section, not even a folded header
        // line (`SectionView` draws a section's title in capitals; the card titles are not).
        #expect(!nodes.shows("MEETINGS"), "meetings still a list section:\n\(dump)")
        #expect(!nodes.shows("SCOUT DIGEST"), "digest still a list section:\n\(dump)")
        // To Do never folds: its card is on the page without a click.
        #expect(nodes.shows("Review the tracing job"), "To Do folded:\n\(dump)")
    }

    /// A Meetings section whose only content is yesterday's as-run table under a `<details>`, and a digest
    /// holding only KB Growth lines: both cards are drawn, the archive as one closed line with its summary,
    /// the growth lines directly.
    @Test func archivedMeetingsAndGrowthOnlyDigestKeepTheirCards() async throws {
        let day = """
            # Action Items — Wednesday, December 9, 2026

            ## 🟡 To Do
            - [ ] [#XI7391] Review the tracing job for Priya

            ## 📅 Meetings

            <details><summary>Yesterday, the as-run table</summary>

            | Time | Meeting | Prep | Status |
            |------|---------|------|--------|
            | 08:00 | Retro with Sam |  | done |

            </details>

            ## 📋 Scout Digest — Dec 9 (14:05)

            ### KB Growth Today
            - Two new people notes, one for Priya

            """
        let nodes = try await Self.briefingNodes(width: 1280, day: day, until: {
            $0.shows("Meetings today") && $0.shows("What Scout did") && $0.shows("Two new people notes")
        })
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.shows("Meetings today"), "meetings card missing:\n\(dump)")
        #expect(nodes.shows("Yesterday, the as-run table"), "archive line missing:\n\(dump)")
        #expect(!nodes.shows("Retro with Sam"), "archive should start folded:\n\(dump)")
        #expect(nodes.shows("What Scout did"), "digest card missing:\n\(dump)")
        #expect(nodes.shows("Two new people notes"), "growth lines not shown directly:\n\(dump)")
        #expect(!nodes.shows("Show all"), "growth lines behind a link:\n\(dump)")
    }

    /// The page's own header: the title and the day once, the status line, the search field and the day
    /// controls, where the window toolbar and the big date line used to be.
    @Test func headerShowsTitleDayStatusSearchAndDayNavigation() async throws {
        for width: CGFloat in [1280, LayoutSize.pageWidth(window: LayoutSize.windowWidths[0])] {
            let nodes = try await Self.briefingNodes(width: width)
            let dump = nodes.map(\.description).joined(separator: "\n")
            let day = BriefingHeaderModel.dayTitle(ActionItemsDay.today(), calendar: .current,
                                                   locale: Locale(identifier: "en_US"))
            #expect(nodes.shows("Daily Briefing"), "title missing at \(width):\n\(dump)")
            let dayNodes = nodes.filter { $0.label.contains(day) || $0.value.contains(day) }
            #expect(dayNodes.count == 1, "the day should show once, in the header, at \(width):\n\(dump)")
            #expect(nodes.shows("Today · Week "), "status line missing at \(width):\n\(dump)")
            #expect(nodes.shows(" · updated "), "file time missing at \(width):\n\(dump)")
            #expect(nodes.contains { $0.label == BriefingHeader.searchPrompt }, "search missing at \(width):\n\(dump)")
            for control in ["Previous day", "Pick a day", "Next day", "More"] {
                #expect(nodes.contains { $0.label == control && $0.isEnabled }, "\(control) missing at \(width):\n\(dump)")
            }
            // The filter row is under the header while it is open.
            #expect(nodes.contains { $0.label == "Status" }, "filters missing at \(width):\n\(dump)")
        }
    }

    /// Collapsed: one row, no status line, and a chip naming the filters that are not at their default.
    @Test func collapsedHeaderNamesTheActiveFilters() async throws {
        @FocusState var focused: Bool
        func header(collapsed: Bool) -> some View {
            BriefingHeader(collapsed: collapsed, dayTitle: "Tuesday, December 8",
                           statusLine: "Today · Week 50 · Q4 · updated 07:30",
                           search: .constant(""), searchFocused: $focused,
                           date: .constant(Date()), today: Date(),
                           activeFilters: ["Snoozed", "Board"], showFilters: {},
                           selectToCopy: nil, isSelecting: false, revealInFinder: {}, openInObsidian: nil)
        }
        let collapsed = await AccessibilityTree.nodes(of: header(collapsed: true), size: CGSize(width: 900, height: 80))
        let dump = collapsed.map(\.description).joined(separator: "\n")
        #expect(collapsed.shows("Daily Briefing"), "title missing:\n\(dump)")
        #expect(collapsed.shows("Snoozed · Board"), "filter chip missing:\n\(dump)")
        #expect(!collapsed.shows("Week 50"), "status line still shown:\n\(dump)")
        #expect(collapsed.contains { $0.label == "Previous day" }, "day controls missing:\n\(dump)")
        let open = await AccessibilityTree.nodes(of: header(collapsed: false), size: CGSize(width: 900, height: 160))
        #expect(open.shows("Week 50"), "status line missing:\n\(open.map(\.description).joined(separator: "\n"))")
        #expect(!open.shows("Snoozed · Board"), "the chip is for the collapsed header only")
    }

    /// Folded at the narrowest page the window allows, on an earlier day with three or four filters named in
    /// the chip: the title block (title, day and chip) never runs under the search field, and the controls are
    /// never pushed off the page's right edge; the search field and the day text give way instead. Before, the
    /// tools always took their ideal width and the header grew past the page.
    @Test func foldedHeaderKeepsTheTitleClearOfItsControlsAtTheMinimumWindow() async throws {
        // The size change spans async tree reads. Keep it out of window tests comparing row frames.
        await KeyWindowGate.acquire()
        defer { KeyWindowGate.release() }
        @FocusState var focused: Bool
        let width = LayoutSize.pageWidth(window: LayoutSize.windowWidths[0])
        let previous = TextScale.shared.size
        defer { TextScale.shared.size = previous }
        for names in [["Snoozed", "Urgent", "Watching"], ["Snoozed", "Urgent", "To Do", "Watching"]] {
            let header = BriefingHeader(collapsed: true, dayTitle: "Wednesday, September 30",
                                        statusLine: "Earlier day · Week 40 · Q3 · updated 07:30",
                                        search: .constant(""), searchFocused: $focused,
                                        date: .constant(Date()), today: Date(),
                                        activeFilters: names, showFilters: {},
                                        selectToCopy: nil, isSelecting: false, revealInFinder: {}, openInObsidian: nil)
            let chip = names.joined(separator: " · ")
            for scale in [TextScale.Size.standard, .largest] {
                TextScale.shared.size = scale
                let nodes = await AccessibilityTree.nodes(of: header, size: CGSize(width: width, height: 80))
                let dump = nodes.map { "\($0) frame=\($0.frame)" }.joined(separator: "\n")
                let title = try #require(nodes.first { $0.label.hasPrefix("Daily Briefing") && $0.frame != .zero },
                                         "\(dump)")
                let filters = try #require(nodes.first { $0.label == chip && $0.frame != .zero }, "\(dump)")
                let search = try #require(
                    nodes.first { $0.label == BriefingHeader.searchPrompt && $0.frame != .zero }, "\(dump)")
                let at = "\(names.count) names, \(scale), \(width) pt"
                #expect(!title.frame.intersects(search.frame), "title under the search field (\(at)):\n\(dump)")
                #expect(!filters.frame.intersects(search.frame), "chip under the search field (\(at)):\n\(dump)")
                #expect(filters.frame.maxX <= search.frame.minX,
                        "chip past the search field (\(at)): chip \(filters.frame), search \(search.frame)")
                // Nothing is pushed past the page's right edge either: the controls stay on the page. Not
                // checked for four names at the Largest text size, where the title, the chip and the narrowest
                // controls together are wider than the page (the chip does not shorten).
                guard names.count == 3 || scale == .standard else { continue }
                let more = try #require(nodes.first { $0.label == "More" && $0.frame != .zero }, "\(dump)")
                #expect(more.frame.maxX <= title.frame.minX - 22 + width + 0.5,
                        "More pushed off the page (\(at)):\n\(dump)")
            }
        }
    }

    /// `BriefingHeaderModel.headerGivesBack` bounds what collapsing gives the list: the open header and the
    /// filter row, less the collapsed header. Measured at the standard and the largest text size, on the
    /// narrowest and a wide page.
    @Test func collapsingGivesBackNoMoreThanTheBound() throws {
        let vault = try SmokeVault(); defer { vault.tearDown() }
        @FocusState var focused: Bool
        var filter = ActionItemsFilter.default
        var view = ActionItemsViewMode.list
        func header(collapsed: Bool) -> some View {
            BriefingHeader(collapsed: collapsed, dayTitle: "Wednesday, September 30",
                           statusLine: "Earlier day · Week 40 · Q3 · updated 07:30",
                           search: .constant(""), searchFocused: $focused,
                           date: .constant(Date()), today: Date(),
                           activeFilters: ["Snoozed", "Urgent", "Board"], showFilters: {},
                           selectToCopy: nil, isSelecting: false, revealInFinder: {}, openInObsidian: nil)
        }
        let strip = BriefingFilterStrip(filter: Binding(get: { filter }, set: { filter = $0 }),
                                        view: Binding(get: { view }, set: { view = $0 }))
            .environmentObject(vault.state.displayProfileService)
        let previous = TextScale.shared.size
        defer { TextScale.shared.size = previous }
        for scale in [TextScale.Size.standard, .largest] {
            TextScale.shared.size = scale
            for width in [LayoutSize.pageWidth(window: LayoutSize.windowWidths[0]), 1059] {
                let proposal = CGSize(width: width, height: 2000)
                let open = LayoutHarness.size(of: header(collapsed: false), proposing: proposal).height
                    + LayoutHarness.size(of: strip, proposing: proposal).height
                let folded = LayoutHarness.size(of: header(collapsed: true), proposing: proposal).height
                #expect(open - folded <= BriefingHeaderModel.headerGivesBack,
                        "collapsing gives \(open - folded) pt at \(scale), \(width) pt")
                #expect(open - folded > 0)
            }
        }
    }

    /// Too narrow for the rail: its cards follow the list's last section, inside the list's scroll view.
    @Test func railBelowTheListWhenNarrow() async throws {
        let nodes = try await Self.briefingNodes(width: 800)
        let dump = nodes.map(\.description).joined(separator: "\n")
        #expect(nodes.element("briefing-rail-below") != nil, "rail not below the list:\n\(dump)")
        #expect(nodes.element("briefing-rail-beside") == nil, "rail still beside the list:\n\(dump)")
        #expect(nodes.shows("Meetings today"), "meetings card missing:\n\(dump)")
        #expect(nodes.shows("What Scout did"), "digest card missing:\n\(dump)")
    }

    // MARK: - Sessions header and detail pane

    @Test("the Sessions header never wraps its title and fits the board's width")
    func sessionsHeaderFits() async throws {
        let vault = try await Self.loadedVault(); defer { vault.tearDown() }
        let service = vault.state.sessionIndexService
        let index = try #require(service.index)
        // The counts line at its longest: every section has sessions.
        let header = SessionsHeader(summary: SessionsPage(index: index).summary, service: service)

        let minimum = LayoutHarness.minimumWidth(of: header, height: 400)
        let title = LayoutHarness.size(of: Text("Sessions").font(DS.font(.display, .serif, weight: .medium)),
                                       proposing: CGSize(width: 10_000, height: 100)).height
        for window in LayoutSize.windowWidths {
            let page = LayoutSize.pageWidth(window: window)
            let pane = SessionsView.DetailPane.layout(pageWidth: page, hasSelection: true)
            guard case .shown(let paneWidth, _) = pane else { Issue.record("no pane with a selection"); continue }
            let board = page - paneWidth - 1
            #expect(minimum <= board, "header needs \(minimum) pt; the board gets \(board) pt at \(window) pt")
            // Title (one line) + freshness (at most two) + controls + chips +
            // padding. A title squeezed into "Session" / "s" is taller.
            let height = LayoutHarness.height(of: header, width: board)
            #expect(height <= title + 2 * 16 + 120, "header is \(height) pt tall at \(window) pt")
        }
    }

    @Test("the detail pane steps aside on a narrow page with nothing selected")
    func detailPaneLayout() {
        typealias Pane = SessionsView.DetailPane
        #expect(Pane.layout(pageWidth: nil, hasSelection: false) == .shown(width: 380, closable: false))
        #expect(Pane.layout(pageWidth: 1379, hasSelection: false) == .shown(width: 380, closable: false))
        #expect(Pane.layout(pageWidth: 1059, hasSelection: true) == .shown(width: 380, closable: false))
        #expect(Pane.layout(pageWidth: 879, hasSelection: false) == .hidden)
        #expect(Pane.layout(pageWidth: 879, hasSelection: true) == .shown(width: 340, closable: true))
    }

    /// UI audit T4: Sessions' empty "Pick a session" pane took about a quarter of the
    /// window at 1280 and 1600 pt. With nothing picked it steps aside at every width.
    @Test("Sessions hides its detail pane until a session is picked, and can always close it")
    func sessionsDetailPaneHidesWhenEmpty() {
        typealias Pane = SessionsView.DetailPane
        for window in LayoutSize.windowWidths {
            let page = LayoutSize.pageWidth(window: window)
            #expect(Pane.layout(pageWidth: page, hasSelection: false, hidesWhenEmpty: true) == .hidden, "\(window) pt")
            guard case .shown(_, let closable) = Pane.layout(pageWidth: page, hasSelection: true, hidesWhenEmpty: true)
            else { Issue.record("no pane with a selection at \(window) pt"); continue }
            #expect(closable, "\(window) pt")
        }
        #expect(Pane.layout(pageWidth: 1379, hasSelection: true, hidesWhenEmpty: true) == .shown(width: 380, closable: true))
        #expect(Pane.layout(pageWidth: 879, hasSelection: true, hidesWhenEmpty: true) == .shown(width: 340, closable: true))
        #expect(Pane.layout(pageWidth: nil, hasSelection: false, hidesWhenEmpty: true) == .hidden)
    }

    @Test("Schedules closes its pane only when compact, and never over a new slot or unsaved edits")
    func schedulesCloseRule() {
        let compact = DetailPaneLayout.shown(width: 340, closable: true)
        let regular = DetailPaneLayout.shown(width: 380, closable: false)
        #expect(SchedulesView.canCloseDetail(pane: compact, isNewDraft: false, isDirty: false))
        // A dirty edit of an existing slot survives Esc and the close button.
        #expect(!SchedulesView.canCloseDetail(pane: compact, isNewDraft: false, isDirty: true))
        #expect(!SchedulesView.canCloseDetail(pane: compact, isNewDraft: true, isDirty: false))
        // At full width Esc never closes the pane, dirty or not.
        #expect(!SchedulesView.canCloseDetail(pane: regular, isNewDraft: false, isDirty: false))
        #expect(!SchedulesView.canCloseDetail(pane: .hidden, isNewDraft: false, isDirty: false))
    }

    @Test("a long project name is shortened in the middle")
    func projectMenuTitle() {
        #expect(SessionsHeader.menuTitle("example-repo") == "example-repo")
        let long = "the-quarterly-cross-team-observability-and-cost-attribution-initiative-0"
        let short = SessionsHeader.menuTitle(long)
        #expect(short.count == 22)
        #expect(short.hasPrefix("the-quarter"))
        #expect(short.hasSuffix("itiative-0"))
        #expect(short.contains("…"))
    }

    // MARK: - Other width rules

    @Test("Control Center moves its rail under the main column only at the minimum window")
    func controlCenterRail() {
        #expect(ControlCenterView.railBelow(pageWidth: nil) == false)
        #expect(ControlCenterView.railBelow(pageWidth: LayoutSize.pageWidth(window: MainWindowSize.minWidth)) == true)
        #expect(ControlCenterView.railBelow(pageWidth: LayoutSize.pageWidth(window: 1100)) == true)
        #expect(ControlCenterView.railBelow(pageWidth: LayoutSize.pageWidth(window: 1280)) == false)
        #expect(ControlCenterView.railBelow(pageWidth: LayoutSize.pageWidth(window: 1600)) == false)
    }

    @Test("the KB Links/Graph panel narrows so the editor keeps its minimum")
    func knowledgeBaseRightPanel() {
        typealias KB = KnowledgeBaseView
        // Unknown width: the stored width, clamped to the drag range.
        #expect(KB.rightPanelWidth(stored: 300, pageWidth: nil) == 300)
        #expect(KB.rightPanelWidth(stored: 9000, pageWidth: nil) == KB.rightPanelMax)
        for window in LayoutSize.windowWidths {
            let page = LayoutSize.pageWidth(window: window)
            for stored in [Double(KB.rightPanelMin), 300, Double(KB.rightPanelMax)] {
                let panel = KB.rightPanelWidth(stored: stored, pageWidth: page)
                let tree = KB.treeWidth(pageWidth: page, panelShown: true)
                let editor = page - tree - 1 - 8 - panel
                #expect(panel >= KB.rightPanelMin)
                #expect(tree >= KB.minTreeWidth)
                // At every size the window allows, the editor keeps its minimum.
                #expect(editor >= KB.minEditorWidth - 0.5, "editor gets \(editor) pt at \(window) pt")
            }
            // With no note open (no panel), the tree keeps its full width.
            #expect(KB.treeWidth(pageWidth: page, panelShown: false) == KB.treeWidth)
        }
        #expect(KB.treeWidth(pageWidth: nil, panelShown: true) == KB.treeWidth)
    }

    @Test("the window's minimum is the one these tests check")
    func minimumWindowIsTested() {
        #expect(LayoutSize.windowWidths.first == MainWindowSize.minWidth)
        #expect(LayoutSize.minimumWindowHeight == MainWindowSize.minHeight)
        // Lowered from 1100 × 640 (UI audit #8/#98).
        #expect(MainWindowSize.minWidth < 1100)
    }

    @Test("the adaptive control names the chosen option")
    func adaptiveSegmentLabel() {
        let options: [(label: String, value: RunDetailTab)] = RunDetailTab.allCases.map { ($0.displayName, $0) }
        #expect(AdaptiveSegmentedControl<RunDetailTab>.currentLabel(.feedback, in: options) == "Feedback")
    }

    @Test("the run detail's tabs fit the 460 pt side panel")
    func runDetailTabsFit() {
        var tab = RunDetailTab.summary
        let control = AdaptiveSegmentedControl(
            selection: Binding(get: { tab }, set: { tab = $0 }),
            options: RunDetailTab.allCases.map { ($0.displayName, $0) },
            minSegmentWidth: 70, accessibilityTitle: "Run detail tab")
        // The side panel is 460 pt; RunDetailView pads 16 on each side.
        #expect(LayoutHarness.minimumWidth(of: control, height: 60) <= 460 - 32)
    }

    // MARK: - Settings window

    /// Settings is the ⌘, window, not a page (UI audit #10): each tab must
    /// fit the window's minimum width and render at its sizes.
    static let settingsSizes: [CGSize] = [CGSize(width: 620, height: 460), CGSize(width: 680, height: 620),
                                          CGSize(width: 900, height: 900)]

    static func settings(_ tab: SettingsTab, in vault: BigVault) -> some View {
        SettingsView(initialTab: tab)
            .environmentObject(vault.state)
            .environmentObject(vault.updates)
    }

    @Test("every Settings tab fits the Settings window's minimum width and renders at its sizes",
          arguments: SettingsTab.allCases)
    func settingsTabFits(_ tab: SettingsTab) async throws {
        let vault = try await Self.loadedVault(); defer { vault.tearDown() }
        let needed = LayoutHarness.minimumWidth(of: Self.settings(tab, in: vault), height: 460)
        #expect(needed <= 620, "Settings ▸ \(tab.title) needs \(needed) pt; the window's minimum is 620 pt")
        for size in Self.settingsSizes {
            ViewHost.render(Self.settings(tab, in: vault), size: size)
            LayoutHarness.snapshot(Self.settings(tab, in: vault), size: size, name: "settings-\(tab.rawValue)")
        }
    }

    // MARK: - Largest text size (review shots)

    /// Every page and Settings tab at Settings ▸ General ▸ Text size ▸
    /// Largest (×1.4), for a visual check of leading and of fixed-height rows
    /// holding mono text.
    /// Gated on `SCOUT_LARGEST_SNAPSHOTS` as well as `SCOUT_LAYOUT_SNAPSHOTS`, and
    /// meant to run alone: it sets the app-wide `TextScale.shared` to Largest,
    /// which races the width tests in other suites running at the same time
    /// (the Sessions header measured 560 pt for a 508 pt board). Run each one on
    /// its own, one at a time (the two also race each other: one resets the
    /// scale while the other expects Largest), e.g.
    /// `TEST_RUNNER_SCOUT_LAYOUT_SNAPSHOTS=<dir> TEST_RUNNER_SCOUT_LARGEST_SNAPSHOTS=1 xcodebuild test …
    /// -only-testing:ScoutTests/PageLayoutTests/largestTextSnapshots()`, then the same with
    /// `-only-testing:ScoutTests/DetailSmokeTests/monoPaneSnapshots()`.
    @Test("every page and Settings tab renders at the Largest text size (review shots)",
          .enabled(if: LayoutHarness.largestSnapshotsEnabled))
    func largestTextSnapshots() async throws {
        let vault = try await Self.loadedVault(); defer { vault.tearDown() }
        let previous = TextScale.shared.size
        TextScale.shared.size = .largest
        defer { TextScale.shared.size = previous }
        for item in SidebarItem.allCases {
            let size = CGSize(width: 1280, height: 900)
            ViewHost.render(Self.window(item, in: vault), size: size)
            LayoutHarness.snapshot(Self.window(item, in: vault), size: size, name: "largest-window-\(item)")
        }
        for tab in SettingsTab.allCases {
            let size = CGSize(width: 680, height: 620)
            LayoutHarness.snapshot(Self.settings(tab, in: vault), size: size, name: "largest-settings-\(tab.rawValue)")
        }
    }

    // MARK: - Every page

    @Test("every page renders at the minimum, 1100, 1280 and 1600 pt and the minimum height", arguments: SidebarItem.allCases)
    func pageRendersAtEverySize(_ item: SidebarItem) async throws {
        let vault = try await Self.loadedVault(); defer { vault.tearDown() }
        for width in LayoutSize.windowWidths {
            for height in [LayoutSize.minimumWindowHeight, 900] {
                let size = CGSize(width: width, height: height)
                ViewHost.render(Self.window(item, in: vault), size: size)
                LayoutHarness.snapshot(Self.window(item, in: vault), size: size, name: "window-\(item)")
            }
        }
    }
}
