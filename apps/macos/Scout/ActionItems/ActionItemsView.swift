import Combine
import SwiftUI

struct ActionItemsView: View {
    @EnvironmentObject var docService: ActionItemsDocumentService
    @EnvironmentObject var writerBox: ActionItemsWriterBox
    @EnvironmentObject var envCheck: ActionItemsEnvironmentState
    @EnvironmentObject var displayProfile: DisplayProfileService
    @EnvironmentObject var vaultUndo: VaultUndoController
    @Environment(\.undoManager) private var undoManager
    let scoutDirectory: URL
    let actionItemsDirectory: URL
    /// The start of today. Tests pass a fixed one; the app reads the clock.
    let now: () -> Date

    @State var displayedDate: Date
    /// Redraws the page at midnight: the day it shows may have just become an earlier one, and its banner
    /// and read-only controls follow. The page stays on that day, so nothing typed in a row or a page is lost.
    @ObservedObject private var dayTick = DayTick.shared
    @State private var filter = ActionItemsFilter.default
    /// Sort and grouping for the current document, filter and profile, rebuilt
    /// only when one of them changes (#83/#88). `nil` with the default profile.
    @State private var layout: ActionItemsLayout?
    /// Done, Snooze, Reopen and comments, for every row and page this view shows, and the page's toast.
    @State var writes: ActionItemWrites
    /// The pages open over the list (an action item, a note, the digest). The list stays alive under them.
    @State var stack: BriefingStack
    /// Bumped by the window when something asks for the Daily Briefing: the pages close.
    let homeRequest: Int
    /// Opens another page of the window (the digest page's Health and Changes links).
    let openPage: (SidebarItem) -> Void
    @State private var isSelecting = false
    @State private var selectedTaskIDs: Set<UUID> = []
    /// Cached IDs the bulk bar's Select all / "all selected" check operate
    /// on. Recomputed only when the document, filter, or selection mode
    /// changes — never per body evaluation, and never per checkbox tap
    /// (#83/#88 hot path).
    @State private var visibleSelectableIDs: Set<UUID> = []
    /// How many rows each section builds, keyed by section id. The id survives
    /// the reparse after an app write, so a write keeps what "Show more"
    /// revealed; it includes the section's position, so an engine rewrite
    /// that adds or drops a section above resets the ones below. Reset per day.
    @State var windows: [UUID: TaskWindow] = [:]
    /// Which sections are open (`ListFolding`). Page state, so the page opens
    /// short on every visit; reset per day like `windows`.
    @State var folding = ListFolding()
    /// The cursor row Back from a page paged in; scrolled to once it appears.
    @State var pendingScrollID: UUID?
    /// The action item a page last wrote to and its place in the list before the write (`putCursor`).
    @State var leftRow: LeftRow?
    @Environment(\.askFieldFocused) private var askFieldFocused
    @FocusState private var searchFocused: Bool
    /// The keyboard-current row (#50) and the list's own focus, which the
    /// arrow keys need. See `ActionItemsKeyboardContext`.
    @State var cursorTaskID: UUID?
    /// False from a mouse click on a row until a key moves the cursor or the list loses the keys: the click
    /// keeps its position for the next arrow key without drawing the keyboard ring.
    @State private var keyboardCursorVisible = true
    @State var navigableRows: [ActionItemsKeyboardContext.Row] = []
    @State private var commentEditorFocused = false
    /// One floating row launcher for the whole list, including archive groups and other sections.
    @State private var rowBar: RowBar?
    @State private var openRequest: ActionItemsKeyboardContext.OpenRequest?
    /// Loaded after publication, with the previous parse retained across rewrites of today.
    @State private var rowFacts = BriefingRowFacts.none
    @State private var previousDayCache = DayChanges.PreviousCache()
    /// Workstream names by tag (upper-cased), from `topics.md` and `topic-names.md`: read once per reparse
    /// for the whole list, never per row.
    @State private var workstreamNames: [String: String] = [:]
    @FocusState var listFocused: Bool
    /// Holds the keys between one page and the next (`stackChanged`).
    @State var pageSlotHolder = PageSlotHolder.Box()
    /// What was typed on a page and not sent, kept while another page is over it (`PageDrafts`).
    @State var drafts = PageDrafts()
    /// Each meeting page's file editor, kept while its page is on the stack (`MeetingEditors`).
    @State var meetingEditors = MeetingEditors()
    /// A click on a row gives the list the keys once its actions have run.
    @State private var clickFocus = CardClickFocus()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.openSettings) private var openSettings
    /// The window's: opens a note on the Knowledge Base page.
    @Environment(\.openKBNote) var openKBNote
    /// The window's questions, for a question's page on this stack (`BriefingStackPages.questionPage`).
    @Environment(\.questionsService) var questionsService
    @Environment(\.questionsWriter) var questionsWriter
    /// Whether the meetings and digest rail sits beside the list (`BriefingLayout`). Only this boolean
    /// is kept, read from the page's own width, which the rail cannot change (#83).
    @State private var railBeside = false
    /// The rail's meetings and digest, rebuilt only when the document changes (`refreshRail`).
    @State var railContent = BriefingRail.Content.empty
    /// The read of the meeting rows' files (`refreshRail`): cancelled when the document changes again.
    @State private var railFilesTask: Task<Void, Never>?
    /// Whether the header is folded to one row: set only from the list's scroll offset, as a boolean
    /// (`BriefingHeaderModel.isCollapsed`), so scrolling redraws the page once per fold and not per pixel.
    @State private var headerCollapsed = false
    /// Bumped by the header's filter chip; the list scrolls to its top, where the filters are.
    @State private var scrollToTopRequest = 0
    /// Where the list last stood, for the fold decided when typing ends (`briefingHeaderFold`).
    @State private var lastScroll = LastScroll()
    @Environment(\.locale) var locale

    /// `startingOn` opens the page on another day than today; tests use it to render an earlier day.
    /// `startingRoute` opens it with that page over the list. `writes` lets a test watch the write path's
    /// lifetime; the app passes none. `now` is today's start (`ActionItemsDay.today()`); tests fix it.
    init(scoutDirectory: URL, actionItemsDirectory: URL, startingOn: Date? = nil,
         startingRoute: BriefingRoute? = nil, homeRequest: Int = 0, writes: ActionItemWrites? = nil,
         openPage: @escaping (SidebarItem) -> Void = { _ in },
         now: @escaping () -> Date = { ActionItemsDay.today() }) {
        self.scoutDirectory = scoutDirectory
        self.openPage = openPage
        self.actionItemsDirectory = actionItemsDirectory
        self.homeRequest = homeRequest
        self.now = now
        _displayedDate = State(initialValue: startingOn ?? now())
        var stack = BriefingStack()
        if let startingRoute { stack.push(startingRoute, resolveMeeting: Self.meetingResolver(scoutDirectory)) }
        _stack = State(initialValue: stack)
        _writes = State(initialValue: writes ?? ActionItemWrites(today: now))
    }

    var body: some View {
        ZStack {
            listPage
                // Under a page the list stays alive, so its scroll, folds and cursor are there on Back, but
                // nothing reaches it: not the pointer, not Tab, not VoiceOver.
                .opacity(stack.top == nil ? 1 : 0)
                .disabled(stack.top != nil)
                .accessibilityHidden(stack.top != nil)
                // Nor a scroll wheel over the page: the list's scroll offset folds its header, which is
                // observed state.
                .allowsHitTesting(stack.top == nil)
            if let top = stack.top {
                page(for: top)
                    // One drawn page per page of the stack: a key that only follows the same action item keeps it.
                    .id(stack.topID)
                    .background(DS.Paper.base)
                    .environment(\.actionItemsWritesEnabled,
                                 Self.writesEnabled(envCheck.result, displayed: displayedDate, today: now()))
            }
        }
        .environment(\.actionItemDayFile, currentDayFile)
        // The page slot's key holder, outside the page and its `.id(top)` (a modifier after `.id` is rebuilt
        // with the page): when a page replaces another it holds the keys until the new page takes them a
        // turn later, and an Esc in that turn goes Back (`stackChanged`).
        .background { PageSlotHolder(holder: pageSlotHolder) { if stack.top != nil { stack.back() } } }
        .overlay(alignment: .top) {
            ZStack {
                if let t = writes.toast {
                    toastView(t)
                        .padding(.top, 12)
                        .transition(.move(edge: .top).combined(with: .opacity))
                }
            }
            .animation(reduceMotion ? nil : .easeOut(duration: 0.18), value: writes.toast)
        }
        .onAppear {
            wireWrites()
            load()
            relayout()
            refreshRail()
            reconcileCursor()
        }
        .onChange(of: undoManager) { _, _ in wireWrites() }
        .background { IndexGenerationWatcher { readRailFiles() } }
        // The context's closures read this view's state, so they hold the `@State` box that holds `writes`:
        // a cycle until the context goes. Only the whole view going clears it; a page pushed over the list
        // keeps it, and the pages share it.
        .onDisappear {
            writes.context = nil
            railFilesTask?.cancel()
            // Its meeting pages' editors save as when their pages leave the stack (`BriefingStackPages`).
            BriefingStackPages.stackGone(editors: meetingEditors)
        }
        // Opening the page with the check failed tries it once more.
        .task {
            if !envCheck.result.ok { await envCheck.recheck?() }
        }
        .onChange(of: displayedDate) { _, _ in
            rowBar = nil
            endSelectionMode()
            windows = [:]
            folding = ListFolding()
            headerCollapsed = false
            load()
        }
        .onChange(of: viewMode) { _, newValue in
            rowBar = nil
            if newValue != .list { endSelectionMode() }
            // Only the List scrolls under the header; the other views open it.
            headerCollapsed = false
        }
        // Selection may only reference tasks that still exist and are still
        // visible: parser stableIDs are index-derived, so any reparse (every
        // write op, every watched external rewrite) can invalidate them, and
        // a filter/search change can hide checked rows that would otherwise
        // be silently copied.
        // Relayout first: the selection reads the drawn (arranged) rows.
        .onChange(of: docService.state) { _, _ in
            relayout()
            refreshRail()
            reconcileSelection()
            reconcileCursor()
            followToggledPage()
        }
        .onChange(of: filter) { _, _ in
            relayout()
            reconcileSelection()
            reconcileCursor()
        }
        .onChange(of: display) { _, _ in
            relayout()
            reconcileSelection()
            reconcileCursor()
        }
        .onChange(of: windows) { _, _ in reconcileCursor() }
        // A folded section's rows are off screen: they leave the copy
        // selection, and the keyboard's current row lets go if it was one.
        .onChange(of: folding) { _, _ in
            reconcileSelection()
            reconcileCursor(lettingGoOfFolded: true)
        }
        .onChange(of: stack) { old, new in
            if new.top != nil { rowBar = nil }
            stackChanged(from: old, to: new)
        }
        // The list never takes the keys under a page, even when it asked for them as the view appeared. (It
        // keeps them, when it has them, until the page takes them: `stackChanged`.)
        .onChange(of: listFocused) { _, focused in
            if focused, stack.top != nil { listFocused = false }
        }
        .onChange(of: homeRequest) { _, _ in stack.popToList() }
        // The published document is already on screen before the previous day's blocking read begins.
        .task(id: rowFactsRequest) {
            await loadRowFacts()
        }
        // On each reparse, as the action item page and the Workstreams view read them.
        .task(id: docService.revision) {
            let topics = await TopicsFileLoader.loadInBackground(from: actionItemsDirectory)
            guard !Task.isCancelled else { return }
            workstreamNames = ActionItemRow.workstreamNames(topics)
        }
    }

    private func loadRowFacts() async {
        rowFacts.beginLoading(for: displayedDate)
        guard case .loaded(let document) = docService.state,
              document.date == displayedDate else { return }
        let day: Date = displayedDate
        let currentDay: Date = today()
        let directory: URL = scoutDirectory
        let cache: DayChanges.PreviousCache = previousDayCache
        let read: Task<(BriefingRowFacts, DayChanges.PreviousCache), Never> = Task.detached(priority: .utility) {
            var updatedCache: DayChanges.PreviousCache = cache
            let changes: [String: DayChange] = day == currentDay ? DayChanges.load(
                today: document, day: day, scoutDirectory: directory,
                timeZone: .current, now: currentDay, cache: &updatedCache) : [:]
            let spaces = ActionItemSpaces.load(document.sections, scoutDirectory: directory)
            let facts: BriefingRowFacts = BriefingRowFacts(
                changes: changes, day: day, spaces: spaces, spaceOptions: ActionItemSpaces.ordered(Set(spaces.values)))
            return (facts, updatedCache)
        }
        let result: (BriefingRowFacts, DayChanges.PreviousCache) = await read.value
        guard !Task.isCancelled else { return }
        rowFacts = result.0
        if let space = filter.space, !rowFacts.spaceOptions.contains(space) { filter.space = nil }
        previousDayCache = result.1
        relayout()
        reconcileSelection()
        reconcileCursor()
    }

    /// Source identity and size key the read after publication. Revision also covers same-size rewrites.
    private struct RowFactsRequest: Equatable {
        let sourceURL: URL?
        let sourceBytes: Int
        let revision: Int
        let displayed: Date
        let today: Date
    }

    private var rowFactsRequest: RowFactsRequest {
        let document: ActionItemsDocument?
        if case .loaded(let loaded) = docService.state { document = loaded } else { document = nil }
        return RowFactsRequest(sourceURL: document?.sourceURL, sourceBytes: document?.sourceBytes ?? 0,
                               revision: docService.revision, displayed: displayedDate, today: today())
    }

    /// Opens the page of the action item `id` names in the shown day, archive groups included: a row's
    /// click, its line under Recently completed, Return or Space, a Board card.
    private func openItem(id: UUID) {
        guard case .loaded(let doc) = docService.state,
              let task = doc.sections.lazy.flatMap({ $0.tasks + $0.collapsed.flatMap(\.tasks) })
                  .first(where: { $0.id == id }) else { return }
        push(.item(ActionItemKey(task, in: doc.sections)))
    }

    /// The Daily Briefing's own page: banner, header, filters, the list and the bulk bar.
    private var listPage: some View {
        VStack(alignment: .leading, spacing: 0) {
            if !envCheck.result.ok {
                environmentBanner
            }
            header
            if !headerCollapsed {
                BriefingFilterStrip(filter: $filter, view: $displayProfile.currentView)
                    .environment(\.briefingRowFacts, rowFacts)
            }
            content
                .environment(\.briefingRowFacts, BriefingRowFacts(
                    changes: displayedDate == today() ? rowFacts.changes : [:], day: displayedDate,
                    spaces: rowFacts.spaces, spaceOptions: rowFacts.spaceOptions))
                .environment(\.actionItemsWritesEnabled,
                             Self.writesEnabled(envCheck.result, displayed: displayedDate, today: today()))
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
        // One way to open a note from the Daily Briefing (decision 2): every note link under the list page
        // (rows, the rail, Board cards, Workstreams) opens on the page stack, through `openNote`; only the
        // note page's "Open in Knowledge Base" goes to that tab.
        .environment(\.openCrossRef, StableAction(owner: "daily briefing") { openCrossRef($0) })
        .environment(\.openKBNote, StableAction(owner: "daily briefing") { openNote($0) })
        // ⌘F focuses the header's search field, only while the list shows.
        .background {
            Button("Find") { if stack.top == nil { searchFocused = true } }
                .keyboardShortcut(AppShortcut.find)
                .frame(width: 0, height: 0)
                .opacity(0)
        }
        .overlay(alignment: .bottom) {
            if isSelecting {
                bulkCopyBar
                    .padding(.horizontal, 22)
                    .padding(.bottom, 18)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
    }

    private var currentDayFile: String? {
        guard case .loaded(let document) = docService.state else { return nil }
        return BoardWriter.relativePath(of: document.sourceURL, in: scoutDirectory)
    }

    // MARK: - Header

    private var header: some View {
        let today = now()
        let loaded: Bool = { if case .loaded = docService.state { return true } else { return false } }()
        let run: RunStamp? = {
            guard case .loaded(let document) = docService.state else { return nil }
            return RunStamp.latest(in: document.sections)
        }()
        return BriefingHeader(
            collapsed: headerCollapsed,
            dayTitle: BriefingHeaderModel.dayTitle(displayedDate, calendar: .current, locale: locale),
            statusLine: BriefingHeaderModel.statusLine(day: displayedDate, today: today,
                                                       fileModified: loaded ? docService.fileModified : nil,
                                                       run: run,
                                                       calendar: .current, locale: locale),
            search: $filter.searchText,
            searchFocused: $searchFocused,
            date: $displayedDate,
            today: today,
            activeFilters: BriefingHeaderModel.activeFilters(filter, view: viewMode),
            showFilters: {
                // An explicit request for the filters: the header always opens, typing or not, and the list
                // goes up to where they are.
                withMotion(.easeInOut(duration: 0.16)) { headerCollapsed = false }
                scrollToTopRequest += 1
            },
            selectToCopy: viewMode == .list && loaded ? { toggleSelectionMode() } : nil,
            isSelecting: isSelecting,
            revealInFinder: { NSWorkspace.shared.activateFileViewerSelecting([docServiceExpectedURL()]) },
            openInObsidian: loaded ? { openDayFileInObsidian() } : nil
        )
    }

    /// The day file in Obsidian, as the Knowledge Base page opens a note there (the KB's index lacks it).
    private func openDayFileInObsidian() {
        guard let url = BriefingHeaderModel.obsidianURL(of: docServiceExpectedURL(), in: scoutDirectory),
              NSWorkspace.shared.open(url) else { return writes.showToast("Couldn't open the day file in Obsidian.") }
    }

    /// Points the shared write path at this page's services, day and undo manager.
    private func wireWrites() {
        writes.context = .init(
            writer: writerBox.writer,
            documents: docService,
            environment: envCheck,
            vaultUndo: vaultUndo,
            undoManager: undoManager,
            displayedDate: { displayedDate },
            reopened: revealReopened)
    }

    // MARK: - Content

    @ViewBuilder
    private var content: some View {
        // Board mode renders a full-bleed, horizontally scrolling status board.
        // Every other case (List mode, plus the loading/missing/failed states)
        // uses the editorial reading page below.
        if case .loaded(let doc) = docService.state, viewMode == .board {
            BoardView(
                columns: layout?.boardColumns ?? ActionBoardColumn.columns(from: boardSections(doc)),
                scoutDirectory: scoutDirectory,
                density: display.density,
                fields: display.fields,
                openItem: { openItem(id: $0.id) }
            )
        } else if case .loaded(let doc) = docService.state, viewMode == .topics {
            TopicBoardView(
                sections: doc.sections,
                fileDate: doc.date,
                actionItemsDirectory: actionItemsDirectory,
                scoutDirectory: scoutDirectory,
                search: filter.searchText,
                doneRange: displayProfile.binding(\.topics.doneRange)
            )
        } else {
            HStack(alignment: .top, spacing: 0) {
                listContent
                if railBeside, case .loaded(let doc) = docService.state, let rail = rail(doc) {
                    EditorialRule(axis: .vertical)
                    ThinScrollView {
                        rail
                            .accessibilityElement(children: .contain)
                            .accessibilityIdentifier("briefing-rail-beside")
                            .padding(.leading, 16).padding(.trailing, 24).padding(.top, 28).padding(.bottom, 40)
                    }
                    .frame(width: BriefingLayout.railWidth)
                }
            }
            // The page's width comes from the window, never from what the HStack holds, and only the
            // boolean is stored, so flipping it cannot change the width it was read from.
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .onGeometryChange(for: Bool.self) { BriefingLayout.railBeside(pageWidth: $0.size.width) } action: {
                railBeside = $0
            }
        }
    }

    /// Today's meetings and the digest, from the document as parsed (`railContent`); nil when neither has
    /// anything to show.
    private func rail(_ doc: ActionItemsDocument) -> BriefingRail? {
        guard railContent.hasContent else { return nil }
        return BriefingRail(content: railContent, day: displayedDate, today: today(),
                            openMeeting: { key in railContent.ref(for: key).map { push(.meeting($0)) } },
                            openDigestNote: openNote,
                            openDigest: { push(.digest) }, openPage: openPage)
    }

    /// Works out what the rail draws from the loaded document, once per document rather than per body pass.
    private func refreshRail() {
        guard case .loaded(let doc) = docService.state else {
            railFilesTask?.cancel()
            railFilesTask = nil
            railContent = .empty
            return
        }
        // The day the rows are of comes from the document, as the rows do.
        railContent = BriefingRail.Content.make(for: doc, carrying: railContent)
        readRailFiles()
    }

    /// Looks for the meeting rows' files (`BriefingRail.Content.lookup`), cancelling the read before it: the
    /// day file changed, or the Knowledge Base index did (a meeting file written after the day file).
    private func readRailFiles() {
        railFilesTask?.cancel()
        railFilesTask = nil
        let rows = railContent.meetingRows
        guard let stem = railContent.day, !rows.isEmpty else { return }
        // The rows' files and spaces are a few file checks each: read off the main actor, never in `body`.
        let directory = scoutDirectory
        railFilesTask = Task { @MainActor in
            let read = Task.detached(priority: .userInitiated) {
                BriefingRail.Content.lookup(rows: rows, day: stem, scoutDirectory: directory)
            }
            let found = await withTaskCancellationHandler { await read.value } onCancel: { read.cancel() }
            guard !Task.isCancelled, let found else { return }
            railContent = railContent.applying(found, day: stem, rows: rows)
        }
    }

    @ViewBuilder
    private var listContent: some View {
        ScrollViewReader { proxy in
            scrollingList
                // The answer bar of a question in "Scout is asking", floating over the list as the row bars
                // below do. In here, under the list's own modifiers, so its field counts as a comment
                // editor: the list's keys and the cursor row's ⌘↩ stay off while an answer is typed.
                .questionAnswerBar(isListVisible: { stack.top == nil && viewMode == .list })
                .environment(\.taskRowAppeared, StableAction { id in
                    guard id == pendingScrollID else { return }
                    pendingScrollID = nil
                    scroll(to: id, proxy: proxy)
                })
                .environment(\.actionItemsKeyboard, keyboardContext)
                .environment(\.cardClickFocus, clickFocus)
                // A row already built never appears again: scroll to it now (Back from a page).
                .onChange(of: pendingScrollID) { _, id in
                    guard let id, navigableRows.contains(where: { $0.id == id }) else { return }
                    pendingScrollID = nil
                    scroll(to: id, proxy: proxy)
                }
                .onChange(of: scrollToTopRequest) { _, _ in
                    withMotion(.easeInOut(duration: 0.25)) { proxy.scrollTo(Self.listTopID, anchor: .top) }
                }
                .onAppear { clickFocus.start() }
                .onDisappear { clickFocus.stop() }
                .onPreferenceChange(CommentEditorFocusedKey.self) { focused in
                    // A comment sent or cancelled takes its editor (and the
                    // focus) away: hand the keys back to the list unless
                    // another field took them.
                    if commentEditorFocused, !focused, !searchFocused, !askFieldFocused { listFocused = true }
                    commentEditorFocused = focused
                }
                // The list takes keyboard focus (a click on a row, or opening
                // the page) so the arrows move the current row rather than
                // scroll; the current row rings while it has the keys (T4).
                .dsFocusContainer($listFocused, showsCursor: listOwnsKeys)
                // Each handler acts only while the list itself has focus, never
                // for keys typed into a comment editor or left over by a
                // focused button inside it (`listOwnsKeys`).
                .keyboardListNavigation(
                    when: listOwnsKeys,
                    ids: { navigableRows.map(\.id) },
                    selection: Binding(get: { cursorTaskID }, set: {
                        keyboardCursorVisible = true
                        cursorTaskID = $0
                    }),
                    announce: { id in
                        navigableRows.first { $0.id == id }.map { ActionItemsParser.plainSubject($0.subject) }
                    }
                ) { id in
                    scroll(to: id, proxy: proxy, anchor: nil)
                }
                // Return or Space opens the cursor row's page.
                .onKeyPress(keys: [.return, .space], phases: .down) { press in
                    guard listOwnsKeys, press.modifiers.isEmpty, let id = cursorTaskID else { return .ignored }
                    openRequest = .init(id: id, serial: (openRequest?.serial ?? 0) + 1)
                    return .handled
                }
                .onChange(of: openRequest) { _, request in
                    if let request { openItem(id: request.id) }
                }
                .onKeyPress(.escape) {
                    // A page just opened from here: the list keeps the keys until the page takes them, a turn
                    // later (its focus sink must be in the window first). An Esc in that turn goes Back.
                    if stack.top != nil {
                        guard listFocused else { return .ignored }
                        stack.back()
                        return .handled
                    }
                    guard listOwnsKeys, cursorTaskID != nil else { return .ignored }
                    cursorTaskID = nil
                    return .handled
                }
                // Only when nothing holds the keys (the app just opened):
                // arriving from the sidebar leaves them there.
                .dsFocusOnAppear($listFocused)
                // The next arrival is by keyboard unless a click says otherwise.
                .onChange(of: listFocused) { _, focused in if !focused { keyboardCursorVisible = true } }
                .environment(\.rowBar, $rowBar)
                .environment(\.rowBarCanReturnFocus, { stack.top == nil && viewMode == .list })
                .environment(\.rowBarFocusList, { id in
                    guard !searchFocused, !askFieldFocused, !isSelecting else { return }
                    cursorTaskID = id
                    keyboardCursorVisible = false
                    listFocused = true
                })
                // One trailing overlay, outside the list's existing focus and key modifiers. Its anchor
                // reader adds nothing while closed; the list and page stack keep their original structure.
                .overlayPreferenceValue(RowAgentAnchorKey.self, alignment: .topLeading) { anchors in
                    RowAgentOverlay(active: $rowBar, anchors: anchors,
                                    isListVisible: { stack.top == nil && viewMode == .list })
                }
        }
    }

    /// Never under a page: the list may still hold the keys for the turn before the page takes them.
    private var listOwnsKeys: Bool {
        stack.top == nil
            && rowBar == nil
            && ActionItemsKeyboardContext.listOwnsKeys(listFocused: listFocused, commentEditorFocused: commentEditorFocused)
    }

    private var keyboardContext: ActionItemsKeyboardContext {
        ActionItemsKeyboardContext(
            cursorID: cursorTaskID,
            // Arriving by Tab still rings the current or first row (UI audit T4: no silent Tab stop).
            ringID: keyboardCursorVisible
                ? KeyboardListNavigation.ringed(cursorTaskID, in: navigableRows.map(\.id)) : nil,
            // Under a page the list's cursor row keeps its Done, but not ⌘↵: that is the page's comment box's.
            commitKeyFree: stack.top == nil && rowBar == nil && !commentEditorFocused
                && !searchFocused && !askFieldFocused,
            openRequest: openRequest,
            focusCard: StableAction { id in
                keyboardCursorVisible = false
                clickFocus.clicked(id, setCursor: { cursorTaskID = $0 }, focusList: { listFocused = true })
            })
    }

    /// Keep the current row on screen after a write or a filter change: the
    /// same row if it's still drawn, else the one now in its place.
    ///
    /// The arrow keys walk the open sections only. When the reader folds the
    /// section the current row is in (`lettingGoOfFolded`), no row is
    /// current afterwards: the one "now in its place" would be a row they
    /// never chose.
    func reconcileCursor(lettingGoOfFolded: Bool = false) {
        let previous = navigableRows
        guard case .loaded(let doc) = docService.state else {
            navigableRows = []
            cursorTaskID = nil
            return
        }
        navigableRows = ActionItemsKeyboardContext.navigableRows(in: openSections(doc), windows: windows)
        if lettingGoOfFolded, let cursor = cursorTaskID, !navigableRows.contains(where: { $0.id == cursor }) {
            cursorTaskID = nil
            return
        }
        cursorTaskID = ActionItemsKeyboardContext.reconcile(cursor: cursorTaskID, previous: previous, rows: navigableRows)
    }

    /// What the reader is asking the list for: the search and the section chips.
    private var ask: ListFolding.Ask {
        ListFolding.Ask(search: filter.searchText, kinds: filter.kinds)
    }

    /// The sections whose rows are on screen: drawn, and open.
    private func openSections(_ doc: ActionItemsDocument) -> [ActionSection] {
        folding.openSections(in: listSections(doc), ask: ask)
    }

    @ViewBuilder
    private var scrollingList: some View {
        ThinScrollView {
            // Deliberately VStack, not LazyVStack (#83). A lazy stack estimates
            // content height from the items it has realized; that estimate sets
            // the scroll metrics, which set the visible rect, which decides what
            // realizes next. Through this modifier chain the estimate never
            // settles, so scrolling pins the main thread at 100% CPU forever. A
            // day's action items is a bounded list the parser has already fully
            // materialized, so laziness bought nothing here anyway.
            VStack(alignment: .leading, spacing: 0) {
                Color.clear.frame(height: 0).id(Self.listTopID)
                switch docService.state {
                case .idle, .loading:
                    ProgressView()
                        .frame(maxWidth: .infinity, alignment: .center)
                        .padding(.top, 60)
                case .missing(_, let url):
                    missingState(url: url)
                case .failed(let err):
                    Text("Couldn't load file: \(err.localizedDescription)")
                        .foregroundStyle(DS.Status.err)
                        .padding()
                case .loaded(let doc):
                    loadedContent(doc)
                }
            }
            .frame(maxWidth: 1040, alignment: .leading)
            .padding(.horizontal, 42)
            .padding(.top, 28)
            .padding(.bottom, 64)
            .frame(maxWidth: .infinity, alignment: .center)
        }
        .briefingHeaderFold($headerCollapsed, typing: typing, lastScroll: lastScroll)
    }

    /// The search field has the keys and text in it: the header does not fold or unfold under the typing.
    private var typing: Bool { BriefingHeaderModel.isTyping(fieldFocused: searchFocused, searchText: filter.searchText) }

    /// The top of the list, which the header's filter chip scrolls to.
    private static let listTopID = "briefing-list-top"

    /// Editorial reading page: preamble → filtered sections, under the header.
    ///
    /// The page opens short (`ListFolding`): Focus, Urgent and To Do are drawn,
    /// every other section is one header line that opens on a click, and a
    /// section with nothing under its header is left out. Meetings and the
    /// digest are rail cards (`BriefingRail`), never list sections.
    @ViewBuilder
    private func loadedContent(_ doc: ActionItemsDocument) -> some View {
        if !DayWriteRule.allowsWrites(displayed: displayedDate, today: today()) {
            EarlierDayBanner(day: displayedDate) { displayedDate = today() }
        }
        if !doc.preamble.isEmpty {
            preamble(doc.preamble)
        }
        let arranged = layout?.list ?? ActionItemsArrangement.Arranged(sections: listSections(doc), kinds: [:])
        // The extra block comes from the document as parsed; the filters and the arrangement only
        // decide what the list draws.
        let extra = ExtraSections.split(doc.sections).extra
        let railSections = BriefingLayout.railSections(doc.sections)
        let notListed = extra + [railSections.meetings, railSections.digest].compactMap { $0 }
        let drawn = ListFolding.drawn(ExtraSections.removing(notListed, from: arranged.sections))
        let ask = self.ask
        // "Scout is asking" sits under Today's focus, or leads the sections on a day that draws none.
        let beforeAsking = BriefingLayout.sectionBeforeAsking(drawn)
        if beforeAsking == nil { askingBlock }
        ForEach(drawn) { section in
            SectionView(
                section: section,
                displayedDate: displayedDate,
                scoutDirectory: scoutDirectory,
                selection: isSelecting ? $selectedTaskIDs : nil,
                window: window(for: section),
                onShowMore: { showMore(in: section) },
                onShowAll: { showAll(in: filtered(section)) },
                onOp: writes.submit,
                openItem: { openItem(id: $0.id) },
                density: display.density,
                fields: display.fields,
                kinds: arranged.kinds,
                isOpen: folding.isOpen(section, ask: ask),
                onToggle: ListFolding.neverFolds(section) ? nil : { folding.toggle(section, ask: ask) },
                ask: ask,
                workstreamNames: workstreamNames
            )
            if section.id == beforeAsking { askingBlock }
        }
        if ask.isSearching, !ListFolding.holdsTasks(drawn) {
            Text("No action items match “\(ask.search)”.")
                .dsFont(.body, .serif)
                .foregroundStyle(DS.Ink.p3)
                .padding(.top, 20)
        }
        // Too narrow for the rail beside the list: its cards follow the last section. A search hides
        // them, as it hides the extra block; the rail beside the list stays.
        if !railBeside, !ask.isSearching, let rail = rail(doc) {
            rail
                .accessibilityElement(children: .contain)
                .accessibilityIdentifier("briefing-rail-below")
                .padding(.top, 24)
        }
        if !ask.isSearching {
            ExtraSectionsView(sections: extra, day: displayedDate, today: today())
        }
    }

    /// The open questions, today only (`AskingBlock`). It draws nothing on an earlier day, under a search,
    /// on an engine without questions, before any were read or with none open in the shown space; a window without the questions
    /// (a test's) has no block at all.
    @ViewBuilder
    private var askingBlock: some View {
        if let questionsService, let questionsWriter {
            AskingBlock(service: questionsService, showsToday: displayedDate == today(), space: filter.space,
                        searching: ask.isSearching, write: QuestionsView.write(through: questionsWriter),
                        today: now(), open: { push(.question($0)) }, allQuestions: { openPage(.questions) })
        }
    }

    private func window(for section: ActionSection) -> TaskWindow {
        windows[section.id] ?? TaskWindow()
    }

    private func showMore(in section: ActionSection) {
        windows[section.id, default: TaskWindow()].showMore()
        reconcileSelection()
    }

    /// Pass the *filtered* section, the one the row counted. Under a search the
    /// unfiltered section can hold hundreds more rows, which would all be built
    /// once the search clears (`TaskWindow.showAll` caps that as well).
    private func showAll(in section: ActionSection) {
        windows[section.id, default: TaskWindow()].showAll(in: section.tasks)
        reconcileSelection()
    }

    /// Reopening moves a task out of the Done drawer and back to its own row,
    /// which can sit past its section's window (row 400 of To Do, say). Grow
    /// that window so the task lands somewhere visible instead of vanishing
    /// into "N not shown".
    private func revealReopened(subject: String, shortPrefix: String?) {
        // The reparse has landed but `onChange` has not relaid out yet, and
        // the task's row depends on the sort.
        relayout()
        guard case .loaded(let doc) = docService.state,
              let target = ActionItemsLayout.revealTarget(
                  in: listSections(doc), subject: subject, shortPrefix: shortPrefix)
        else { return }
        // Its section may be a folded header line: open it, or the task
        // would leave the Done list and show up nowhere.
        folding.open(target.section)
        windows[target.section, default: TaskWindow()].reveal(target.index)
        reconcileSelection()
    }

    /// `anchor: nil` scrolls only as far as it takes to show the row, as the
    /// arrow keys want; Back from a page centres it.
    private func scroll(to id: UUID, proxy: ScrollViewProxy, anchor: UnitPoint? = .center) {
        // After this update's layout, so a row that just appeared has a frame.
        DispatchQueue.main.async {
            if reduceMotion {
                proxy.scrollTo(id, anchor: anchor)
            } else {
                withAnimation(.easeInOut(duration: 0.25)) { proxy.scrollTo(id, anchor: anchor) }
            }
        }
    }

    /// Preamble — Scout writes 2–3 dense paragraphs at the top of every
    /// daily file. Each one starts with a bolded headline and trails into a
    /// wall of body text that, rendered flat, drowned everything below.
    ///
    /// Redesign: render each paragraph as a collapsible "update card" with
    /// the headline always visible and the body hidden behind a chevron.
    /// Reordered chronologically (earliest update at the top, latest just
    /// before the synthesis "This run's headline" card at the bottom) —
    /// Scout writes the file newest-at-top, which reads backwards as a
    /// timeline. The synthesis card stays last and defaults to expanded.
    private func preamble(_ parts: [String]) -> some View {
        let ordered = reorderedPreamble(parts)
        return VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(ordered.enumerated()), id: \.offset) { idx, raw in
                let split = splitPreamble(raw)
                PreambleCard(
                    headline: split.headline,
                    body: split.body,
                    defaultExpanded: idx == ordered.count - 1
                )
            }
        }
        .frame(maxWidth: 760, alignment: .leading)
        .padding(.bottom, 20)
    }

    /// Sort the parser's raw paragraphs into the reading order described
    /// above: timestamped updates earliest → latest, synthesis headline
    /// pinned at the end. Detection of the headline is by leading
    /// `**This run's headline` text, which is the convention Scout's plugin
    /// uses for the final synthesis paragraph (see
    /// `action-items-YYYY-MM-DD.md` files written by run-briefing.sh).
    fileprivate func reorderedPreamble(_ parts: [String]) -> [String] {
        guard !parts.isEmpty else { return [] }
        var rest = parts
        var headlineParagraph: String? = nil
        if let headlineIdx = rest.lastIndex(where: { isHeadlineParagraph($0) }) {
            headlineParagraph = rest.remove(at: headlineIdx)
        }
        // Scout writes newest-update-at-top; reversing yields chronological.
        let chronological = Array(rest.reversed())
        if let h = headlineParagraph {
            return chronological + [h]
        }
        return chronological
    }

    private func isHeadlineParagraph(_ raw: String) -> Bool {
        let trimmed = raw.trimmingCharacters(in: .whitespaces).lowercased()
        return trimmed.hasPrefix("**this run's headline")
            || trimmed.hasPrefix("**this run’s headline")  // curly-apostrophe variant
    }

    /// Headline and body of one preamble paragraph (`PreambleSplit`).
    fileprivate func splitPreamble(_ raw: String) -> (headline: String, body: String) {
        PreambleSplit.split(raw)
    }

    private var environmentBanner: some View {
        ProblemView(problem: Self.environmentProblem(envCheck.result), actions: environmentActions)
            .padding(.horizontal, 12)
            .padding(.vertical, 6)
    }

    /// Try again reruns the check, so writes come back without a restart;
    /// Open Settings lands on Settings ▸ Engine, where the fix line points.
    private var environmentActions: [ProblemAction] {
        var actions: [ProblemAction] = []
        if let recheck = envCheck.recheck {
            actions.append(.retry { Task { await recheck() } })
        }
        actions.append(ProblemAction("Open Settings") { HelpActions.showEngineSettings(openSettings) })
        return actions
    }

    /// The engine check failed, so Done, Snooze and comments can't be saved:
    /// `writesEnabled(_:)` turns them off, and the banner says so. The
    /// check's own message goes to Details.
    static func environmentProblem(_ result: ActionItemsEnvironmentResult) -> Problem {
        let details = result.message ?? "scoutctl unavailable"
        var problem = result.engineTooOld
            ? Problem.engineTooOld("The Daily Briefing", details: details)
            : Problem.engineUnavailable("The Daily Briefing", details: details)
        problem.impact = "You can read your action items, but marking them done, snoozing and commenting are turned off until it works."
        return problem
    }

    /// Whether the controls that save (Done, Snooze, Reopen, comments)
    /// are on: the engine check passed and the displayed day is today or
    /// later (`DayWriteRule`). Off for the engine check exactly when the
    /// banner above says so; off for an earlier day when its own banner does.
    static func writesEnabled(_ result: ActionItemsEnvironmentResult, displayed: Date, today: Date) -> Bool {
        result.ok && DayWriteRule.allowsWrites(displayed: displayed, today: today)
    }

    /// The error for a refused write: the day rule when the engine check passed, so the message names the
    /// day; otherwise the engine's.
    static func refusal(_ result: ActionItemsEnvironmentResult, displayed: Date, today: Date) -> ActionItemsWritesOffError {
        let earlier = result.ok && !DayWriteRule.allowsWrites(displayed: displayed, today: today)
        return ActionItemsWritesOffError(reason: earlier ? .earlierDay : .engine)
    }

    private func missingState(url: URL) -> some View {
        let isFuture = displayedDate > today()
        return VStack(spacing: 14) {
            Image(systemName: isFuture ? "calendar" : "calendar.badge.exclamationmark")
                .font(DS.symbol(26))
                .foregroundStyle(DS.Ink.p3)
            Text(isFuture
                 ? "No action items yet for \(shortDate(displayedDate)) — snoozed tasks will land here, and the morning briefing will fill it in on the day."
                 : "No action items for \(shortDate(displayedDate)) — morning briefing runs at 08:03.")
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p2)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 440)
            HStack(spacing: 10) {
                if let prev = Calendar(identifier: .iso8601).date(byAdding: .day, value: -1, to: displayedDate) {
                    Button("Previous day") { displayedDate = prev }
                        .buttonStyle(.dsSecondary)
                }
                if !Calendar.current.isDate(displayedDate, inSameDayAs: today()) {
                    Button("Today") { displayedDate = today() }
                        .buttonStyle(.dsSecondary)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(.top, 80)
    }

    private func toastView(_ text: String) -> some View {
        Text(text)
            .font(DS.font(.label))
            .padding(.horizontal, 12)
            .padding(.vertical, 8)
            .background(RoundedRectangle(cornerRadius: 8).fill(.ultraThinMaterial))
            .shadow(radius: 4)
    }

    // MARK: - Date formatting

    private func shortDate(_ d: Date) -> String {
        let fmt = DateFormatter(); fmt.dateStyle = .medium
        fmt.timeZone = .current
        return fmt.string(from: d)
    }

    // MARK: - Actions

    /// How a completed write is undone: the engine's inverse when the op has
    /// one (mark done ↔ reopen, by `[#TAG]`), otherwise restoring the day
    /// file's bytes. nil when the write changed nothing.
    ///
    /// The engine inverse is a `scoutctl action-items` write like any other,
    /// so it asks `writesEnabled` at the moment of undo or redo and refuses
    /// while the engine check fails (R2). A byte restore doesn't run the
    /// engine and isn't gated.
    static func undoStep(for op: WriteOp, result: WriteResult, writer: ActionItemsWriter, date: Date,
                         writesEnabled: @escaping @MainActor () -> Bool = { true },
                         refusal: @escaping @MainActor () -> ActionItemsWritesOffError = { ActionItemsWritesOffError() }) -> UndoStep? {
        if let inverse = op.inverse {
            return UndoStep(
                actionName: op.actionName,
                undo: {
                    guard writesEnabled() else { throw refusal() }
                    _ = try await writer.submit(inverse, displayedDate: date)
                },
                redo: {
                    guard writesEnabled() else { throw refusal() }
                    _ = try await writer.submit(op, displayedDate: date)
                }
            )
        }
        guard let change = result.change else { return nil }
        return .restoring(change) { change, direction in try await writer.restore(change, direction) }
    }

    // MARK: - Bulk copy

    private var bulkCopyBar: some View {
        HStack(spacing: 10) {
            Image(systemName: "checkmark.circle.fill")
                .foregroundStyle(DS.Accent.ink)
            Text("\(selectedTaskIDs.count) selected")
                .font(DS.font(.label, weight: .semibold))
                .foregroundStyle(DS.Ink.p1)
            Button(allVisibleTasksSelected ? "Clear" : "Select all") {
                toggleSelectAll()
            }
            .buttonStyle(.borderless)
            .font(DS.font(.caption))
            .help("Select or clear every action item currently visible")
            Spacer()
            Button {
                copySelected(format: .fullContext)
            } label: {
                Label("Copy", systemImage: "doc.on.doc")
            }
            .buttonStyle(.ds(.primary, size: .small))
            .keyboardShortcut(AppShortcut.copySelected)
            .disabled(selectedTaskIDs.isEmpty)
            .help(ShortcutLabel.help("Copy selected items with full context", AppShortcut.copySelected))

            Menu {
                ForEach([ClaudeLauncher.CopyFormat.concise, .markdownChecklist]) { format in
                    Button {
                        copySelected(format: format)
                    } label: {
                        Label(format.label, systemImage: format.systemImage)
                    }
                }
            } label: {
                Image(systemName: "chevron.down")
                    .frame(width: 22, height: 22)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .disabled(selectedTaskIDs.isEmpty)
            .help("Choose a concise or Markdown copy format")
            .accessibilityLabel("Copy format")

            Button("Done") { endSelectionMode() }
                .buttonStyle(.borderless)
                .help("Exit selection mode")
        }
        .padding(.horizontal, 14)
        .frame(height: 48)
        .frame(maxWidth: 620)
        .background(
            RoundedRectangle(cornerRadius: 12)
                .fill(.ultraThickMaterial)
                .overlay(RoundedRectangle(cornerRadius: 12).strokeBorder(DS.Rule.hard, lineWidth: 0.5))
                .shadow(color: DS.Neumorphic.shadow.opacity(0.45), radius: 12, y: 6)
        )
        .accessibilityElement(children: .contain)
        .accessibilityLabel("Bulk copy controls, \(selectedTaskIDs.count) selected")
    }

    /// Tasks Select all operates on. Excludes the Done section: its rows sit
    /// inside a collapsed-by-default disclosure, and "select everything you
    /// can't see" contradicts the button's promise. Done tasks stay
    /// individually selectable via their own checkboxes in the drawer. For the
    /// same reason, rows past a section's window — never built, so never seen —
    /// are left out.
    /// So are the rows of a folded section.
    private var visibleSelectableTasks: [ActionTask] {
        guard case .loaded(let doc) = docService.state else { return [] }
        return ActionItemsLayout.selectableRows(in: openSections(doc), windows: windows)
    }

    /// Every task the current filter/search leaves visible in an open
    /// section, including the Done list once it is opened (it shows all its
    /// rows) — the widest set a selection is allowed to reference.
    private var visibleTaskIDs: Set<UUID> {
        guard case .loaded(let doc) = docService.state else { return [] }
        return Set(ActionItemsLayout.shownRows(in: openSections(doc), windows: windows).map(\.id))
    }

    private var selectedTasks: [ActionTask] {
        guard case .loaded(let doc) = docService.state else { return [] }
        return doc.sections.flatMap(\.tasks).filter { selectedTaskIDs.contains($0.id) }
    }

    private var allVisibleTasksSelected: Bool {
        !visibleSelectableIDs.isEmpty && visibleSelectableIDs.isSubset(of: selectedTaskIDs)
    }

    /// Re-derive the visible-ID cache and drop selected IDs that no longer
    /// resolve to a visible task (stale after a reparse, or hidden by a
    /// filter change) — keeps the bar's count honest and the copy WYSIWYG.
    private func reconcileSelection() {
        guard isSelecting else { return }
        visibleSelectableIDs = Set(visibleSelectableTasks.map(\.id))
        selectedTaskIDs.formIntersection(visibleTaskIDs)
    }

    private func toggleSelectionMode() {
        if isSelecting {
            endSelectionMode()
            return
        }
        rowBar = nil
        visibleSelectableIDs = Set(visibleSelectableTasks.map(\.id))
        if reduceMotion {
            isSelecting = true
        } else {
            withAnimation(.spring(response: 0.28, dampingFraction: 0.86)) { isSelecting = true }
        }
    }

    private func endSelectionMode() {
        let changes = {
            isSelecting = false
            selectedTaskIDs.removeAll()
        }
        if reduceMotion { changes() } else { withAnimation(.easeInOut(duration: 0.16), changes) }
    }

    private func toggleSelectAll() {
        if allVisibleTasksSelected {
            selectedTaskIDs.removeAll()
        } else {
            selectedTaskIDs.formUnion(visibleSelectableIDs)
        }
    }

    private func copySelected(format: ClaudeLauncher.CopyFormat) {
        let tasks = selectedTasks
        guard !tasks.isEmpty else { return }
        var notes: [UUID: String] = [:]
        for task in tasks {
            if let note = TaskContextNote.load(tag: task.shortPrefix, scoutDirectory: scoutDirectory) {
                notes[task.id] = note
            }
        }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(
            ClaudeLauncher.prompt(for: tasks, format: format, contextNotes: notes),
            forType: .string
        )
        writes.showToast("Copied \(tasks.count) action item\(tasks.count == 1 ? "" : "s") as \(format.label.lowercased()).")
    }

    private func load() {
        Task { await docService.load(date: displayedDate) }
    }

    private func docServiceExpectedURL() -> URL {
        docService.url(for: displayedDate)
    }

    private func boardSections(_ doc: ActionItemsDocument) -> [ActionSection] {
        Self.boardSections(doc.sections, filter: filter, spaces: rowFacts.spaces)
    }

    /// Sections for the board: consolidated, with the kind chips and the search applied as on the List, but
    /// every status. The Board's columns are the statuses, so the status filter would only empty one (Done
    /// under the default Open); the filter strip hides the status chips while the Board is shown.
    static func boardSections(_ sections: [ActionSection], filter: ActionItemsFilter,
                              spaces: [String: String] = [:]) -> [ActionSection] {
        var everyStatus = filter
        everyStatus.status = .all
        return listSections(sections, filter: everyStatus, spaces: spaces)
    }

    var display: ActionItemsDisplay { displayProfile.profile.actionItems }

    /// The session's List/Board choice. The view switch sets it; the tab
    /// opens in the profile's default view.
    var viewMode: ActionItemsViewMode { displayProfile.currentView }

    /// Rebuild the cached sort and grouping. The default profile keeps no
    /// cache and renders the filtered sections directly, as before.
    private func relayout() {
        guard case .loaded(let doc) = docService.state, !ActionItemsLayout.isPassThrough(display) else {
            layout = nil
            return
        }
        layout = ActionItemsLayout.make(
            document: doc.sections, filtered: Self.listSections(doc.sections, filter: filter, spaces: rowFacts.spaces),
            board: Self.boardSections(doc.sections, filter: filter, spaces: rowFacts.spaces), display: display)
    }

    /// The sections the List draws, sorted and grouped by the profile.
    func listSections(_ doc: ActionItemsDocument) -> [ActionSection] {
        ActionItemsLayout.listSections(layout, filtered: Self.listSections(doc.sections, filter: filter, spaces: rowFacts.spaces))
    }

    /// The day's sections with every done task consolidated into Done, then the kind filter applied.
    private static func kindFiltered(_ sections: [ActionSection], filter: ActionItemsFilter) -> [ActionSection] {
        // Consolidate every `[x]` task across the day into the Done section
        // first, then apply the kind filter. The markdown file still owns
        // canonical task placement (per scout-plugin); this is a pure
        // display reorganization so urgent/todo/watching stay focused on
        // open work and the user has a single bottom drawer for "finished
        // today".
        let consolidated = consolidateDoneTasks(sections)
        return consolidated.filter { s in
            filter.kinds.isEmpty || filter.kinds.contains(s.kind)
        }
    }

    /// The sections the List filters: consolidated, then the kind chips, the status and the search applied.
    static func listSections(_ sections: [ActionSection], filter: ActionItemsFilter,
                             spaces: [String: String] = [:]) -> [ActionSection] {
        kindFiltered(sections, filter: filter).map { filter.applied(to: $0, spaces: spaces) }
    }

    /// Move every done task out of its source section and into the Done
    /// section. Sections that lose all their tasks keep their headers and
    /// non-task content (bullets, tables, subheads) so the page structure
    /// stays intact. If the source markdown didn't define a Done section
    /// (e.g. brand-new daily file), one is synthesized at the end.
    ///
    /// Stable: preserves source order for non-done tasks; appends collected
    /// done tasks in the same source order they were discovered, so the
    /// Done section reads top-down through the day's sections.
    fileprivate static func consolidateDoneTasks(_ sections: [ActionSection]) -> [ActionSection] {
        var out: [ActionSection] = []
        var collectedDone: [ActionTask] = []
        var doneSectionIndex: Int? = nil

        for section in sections {
            switch section.kind {
            case .done:
                // Remember slot — we'll merge `collectedDone` into it
                // after the pass.
                doneSectionIndex = out.count
                out.append(section)
            case .focus, .meetings, .digest, .neutral:
                // Non-task sections: leave alone.
                out.append(section)
            case .urgent, .todo, .watching, .personal:
                let openTasks = section.tasks.filter { !$0.done }
                let doneTasks = section.tasks.filter { $0.done }
                collectedDone.append(contentsOf: doneTasks)
                out.append(ActionSection(
                    id: section.id,
                    emoji: section.emoji,
                    title: section.title,
                    kind: section.kind,
                    tasks: openTasks,
                    bullets: section.bullets,
                    tables: section.tables,
                    subheads: section.subheads,
                    collapsed: section.collapsed,
                    subheadLines: section.subheadLines,
                    bulletGroups: section.bulletGroups,
                    lead: section.lead
                ))
            }
        }

        guard !collectedDone.isEmpty else { return out }

        if let idx = doneSectionIndex {
            let original = out[idx]
            out[idx] = ActionSection(
                id: original.id,
                emoji: original.emoji,
                title: original.title,
                kind: .done,
                tasks: original.tasks + collectedDone,
                bullets: original.bullets,
                tables: original.tables,
                subheads: original.subheads,
                collapsed: original.collapsed,
                subheadLines: original.subheadLines,
                bulletGroups: original.bulletGroups,
                lead: original.lead
            )
        } else {
            // No Done section in the source — synthesize one so the
            // collected items don't disappear. Stable id (not a fresh UUID
            // per reparse) so it keeps its identity across writes and doesn't
            // reset the scroll position.
            out.append(ActionSection(
                id: ActionItemsParser.stableID("section|synthesized-done"),
                emoji: "",
                title: "Recently Completed",
                kind: .done,
                tasks: collectedDone,
                bullets: [],
                tables: [],
                subheads: [],
                collapsed: []
            ))
        }
        return out
    }

    private func filtered(_ section: ActionSection) -> ActionSection {
        filter.applied(to: section, spaces: rowFacts.spaces)
    }

    /// Start of *today* in the user's local timezone, matching the engine's
    /// daily-file naming (#46): `now`, which tests fix.
    private func today() -> Date {
        now()
    }
}

/// A boxed writer — actors can't be directly stored in ``@EnvironmentObject``,
/// but a class holding the actor can.
final class ActionItemsWriterBox: ObservableObject {
    let writer: ActionItemsWriter
    let boardWriter: BoardWriter
    init(writer: ActionItemsWriter, boardWriter: BoardWriter) {
        self.writer = writer
        self.boardWriter = boardWriter
    }
}

/// Publishes the environment check result so the view's banner can react.
@MainActor
final class ActionItemsEnvironmentState: ObservableObject {
    @Published var result: ActionItemsEnvironmentResult = .okResult
    /// Runs the check again and publishes its result: the banner's Try
    /// again. `AppState` sets it; nil in previews and view tests.
    var recheck: (@MainActor () async -> Void)?
}

private struct ActionItemsWritesEnabledKey: EnvironmentKey {
    static let defaultValue = true
}

extension EnvironmentValues {
    /// Whether Done, Snooze, Reopen and comments can be saved. Every one of
    /// them runs `scoutctl action-items`, the command the environment check
    /// probes, so when that check fails they are turned off rather than left
    /// to fail one at a time (R2; audit #44).
    var actionItemsWritesEnabled: Bool {
        get { self[ActionItemsWritesEnabledKey.self] }
        set { self[ActionItemsWritesEnabledKey.self] = newValue }
    }
}

/// Calls `changed` when the Knowledge Base index is rebuilt. A view of its own so that the page does not
/// observe the whole service: only this empty view redraws on its changes.
private struct IndexGenerationWatcher: View {
    @EnvironmentObject private var knowledgeBase: KnowledgeBaseService
    let changed: () -> Void

    var body: some View {
        Color.clear
            .frame(width: 0, height: 0)
            .accessibilityHidden(true)
            .allowsHitTesting(false)
            .onChange(of: knowledgeBase.indexGeneration) { _, _ in changed() }
    }
}
