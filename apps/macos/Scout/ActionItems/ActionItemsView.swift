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

    @State private var displayedDate: Date = Self.today()
    @State private var search = ""
    /// What the page draws for the current file, search and sort
    /// (`ActionItemsPage`), rebuilt only when one of them changes (#83/#88).
    @State private var page = ActionItemsPage()
    /// The Board's columns for the same file, search and sort.
    @State private var columns: [ActionBoardColumn] = []
    /// The details panel over the Board.
    @StateObject private var panel = BoardPanel()
    /// How many rows each of the Board's columns builds. Reset per day.
    @State private var boardWindows: [ActionSection.Kind: TaskWindow] = [:]
    /// Inbox and Loose ends entries the reader closed (the engine's own list).
    @State private var dismissed: Set<String> = []
    /// Whether this engine can close an Inbox or Loose ends entry at all.
    @State private var canDismissEntries = false
    @State private var toast: String?
    @State private var toastTask: Task<Void, Never>?
    @State private var isSelecting = false
    @State private var selectedTaskIDs: Set<UUID> = []
    /// Cached IDs the bulk bar's Select all / "all selected" check operate
    /// on. Recomputed only when the document, search, or selection mode
    /// changes — never per body evaluation, and never per checkbox tap
    /// (#83/#88 hot path).
    @State private var visibleSelectableIDs: Set<UUID> = []
    /// How many rows each section builds, keyed by section id. The id survives
    /// the reparse after an app write, so a write keeps what "Show more"
    /// revealed; it includes the section's position, so an engine rewrite
    /// that adds or drops a section above resets the ones below. Reset per day.
    @State private var windows: [UUID: TaskWindow] = [:]
    /// Which sections are open (`ListFolding`). Page state, so the page opens
    /// short on every visit; reset per day like `windows`.
    @State private var folding = ListFolding()
    /// The row a cross-ref chip just scrolled to, outlined for a moment.
    @State private var highlightedTaskID: UUID?
    @State private var highlightTask: Task<Void, Never>?
    /// A row a cross-ref paged in; scrolled to once it appears.
    @State private var pendingScrollID: UUID?
    @FocusState private var searchFocused: Bool
    /// The keyboard-current card (#50) and the list's own focus, which the
    /// arrow keys need. See `ActionItemsKeyboardContext`.
    @State private var cursorTaskID: UUID?
    @State private var navigableRows: [ActionItemsKeyboardContext.Row] = []
    /// Everything the arrow keys stop on: the cards, and the header line of
    /// each section that folds (`ActionItemsKeyboardContext.stops`).
    @State private var stops: [UUID] = []
    @State private var commentEditorFocused = false
    @State private var toggleRequest: ActionItemsKeyboardContext.ToggleRequest?
    @FocusState private var listFocused: Bool
    /// A click on a card gives the list the keys once its actions have run.
    @State private var clickFocus = CardClickFocus()
    @Environment(\.accessibilityReduceMotion) private var reduceMotion
    @Environment(\.openSettings) private var openSettings
    @Environment(\.openKBNote) private var openKBNote

    var body: some View {
        VStack(alignment: .leading, spacing: 0) {
            if !envCheck.result.ok {
                environmentBanner
            }
            // No control row: the List / Board switch sits beside the date, the
            // search is in the toolbar, and what is rarely needed sits in the
            // toolbar's one menu.
            Group {
                switch displayProfile.currentView.offered {
                case .board: boardContent
                default:     listContent
                }
            }
            .environment(\.actionItemsWritesEnabled, Self.writesEnabled(envCheck.result))
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
        .searchable(text: $search, placement: .toolbar, prompt: "Search tasks, tickets, people…")
        .searchFocused($searchFocused)
        .background {
            Button("Find") { searchFocused = true }
                .keyboardShortcut(AppShortcut.find)
                .frame(width: 0, height: 0)
                .opacity(0)
        }
        .toolbar {
            ToolbarItemGroup(placement: .navigation) {
                DatePickerToolbarItem(date: $displayedDate, today: Self.today())
            }
            ToolbarItem(placement: .primaryAction) {
                Menu {
                    Button(isSelecting ? "Finish Selecting" : "Select Items to Copy") {
                        toggleSelectionMode()
                    }
                    // The Board has no rows to tick.
                    .disabled(!isLoaded || displayProfile.currentView.offered == .board)
                    Divider()
                    Button("Show This Day's File in Finder") {
                        NSWorkspace.shared.activateFileViewerSelecting([docServiceExpectedURL()])
                    }
                } label: {
                    // Named by an icon-only Label's title, not `.accessibilityLabel`: on
                    // macOS 27 that modifier left a menu button reading its symbol's own
                    // name as its label (#1024).
                    Label("More", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
                }
                .help("More: select items to copy, show the day's file")
            }
        }
        .overlay(alignment: .top) {
            if let t = toast {
                ActionItemsToast(text: t)
                    .padding(.top, 12)
                    .transition(.move(edge: .top).combined(with: .opacity))
            }
        }
        .overlay(alignment: .bottom) {
            if isSelecting {
                bulkCopyBar
                    .padding(.horizontal, 22)
                    .padding(.bottom, 18)
                    .transition(.move(edge: .bottom).combined(with: .opacity))
            }
        }
        .onAppear {
            load()
            dismissed = DismissedFileLoader.load(from: actionItemsDirectory)
            rebuild()
        }
        // Opening the page with the check failed tries it once more.
        .task {
            if !envCheck.result.ok { await envCheck.recheck?() }
            canDismissEntries = await writerBox.boardWriter.supportsBoardWrites()
        }
        .onChange(of: displayedDate) { _, _ in
            endSelectionMode()
            windows = [:]
            boardWindows = [:]
            folding = ListFolding()
            load()
        }
        // Selection may only reference tasks that still exist and are still
        // visible: parser stableIDs are index-derived, so any reparse (every
        // write op, every watched external rewrite) can invalidate them, and
        // a search change can hide checked rows that would otherwise be
        // silently copied. `rebuild` builds the page first: the selection and
        // the keyboard read the rows as drawn.
        .onChange(of: docService.state) { _, _ in
            dismissed = DismissedFileLoader.load(from: actionItemsDirectory)
            rebuild()
        }
        .onChange(of: search) { _, _ in rebuild() }
        .onChange(of: display.sort) { _, _ in rebuild() }
        .onChange(of: dismissed) { _, _ in rebuild() }
        // Another page: a write still under way has no panel to report to.
        .onDisappear { panel.item = nil }
        .onChange(of: displayProfile.currentView) { _, _ in
            if isSelecting { endSelectionMode() }
            panel.item = nil
            // An editor open in the List leaves with it.
            commentEditorFocused = false
        }
        .onChange(of: windows) { _, _ in reconcileCursor() }
        // A folded section's rows are off screen: they leave the copy
        // selection, and the keyboard's current card lets go if it was one.
        .onChange(of: folding) { _, _ in
            reconcileSelection()
            reconcileCursor(lettingGoOfFolded: true)
        }
    }

    private var isLoaded: Bool {
        if case .loaded = docService.state { return true }
        return false
    }

    // MARK: - Board

    /// The optional second view: the same file in status columns, at the
    /// page's full width. A card opens its details in a panel over the board.
    private var boardContent: some View {
        ScrollView {
            documentState { _ in
                dateline
                if ask.isSearching, columns.allSatisfy(\.tasks.isEmpty) {
                    noBoardMatches
                } else {
                    BoardView(
                        columns: columns, density: display.density, fields: display.fields,
                        isSearching: ask.isSearching, windows: $boardWindows
                    ) { task in
                        panel.item = OpenBoardItem(taskID: task.id, in: wholeBoard)
                    }
                }
            }
            .padding(.horizontal, 28)
            .padding(.top, 28)
            .padding(.bottom, 64)
        }
        .scrollIndicators(.visible)
        .environment(\.revealTaggedTask, StableAction { openTagged($0) })
        .sheet(item: $panel.item) { item in
            BoardItemSheet(
                item: item, displayedDate: displayedDate, scoutDirectory: scoutDirectory, fields: display.fields,
                isSaving: panel.isSaving, isSavingSlowly: panel.isSavingSlowly, isGone: panel.isGone,
                hasDraft: panel.hasDraft, notice: toast,
                onDraft: { panel.hasDraft = $0 },
                onUndo: { if let undoManager, undoManager.canUndo { undoManager.undo() } },
                onRedo: { if let undoManager, undoManager.canRedo { undoManager.redo() } },
                onClose: { panel.item = nil },
                onOp: { op, line in try await handleBoardOp(op, lineNumber: line, from: item) }
            )
            // Another item's details start afresh; the same item's keep their draft.
            .id(item.id)
            .environment(\.actionItemsWritesEnabled, Self.writesEnabled(envCheck.result))
            .environment(\.revealTaggedTask, StableAction { openTagged($0) })
            // A note opens in the Knowledge Base page, behind this panel.
            .environment(\.openKBNote, openKBNote.map { open in
                StableAction { note in
                    if let why = panel.staysBecause { return setToast(why) }
                    panel.item = nil
                    open(note)
                }
            })
        }
    }

    /// The Board's columns without the search: what the panel follows its item
    /// through, so a search never closes it.
    private var wholeBoard: [ActionBoardColumn] {
        guard case .loaded(let doc) = docService.state else { return [] }
        return ActionBoardColumn.board(from: doc.sections, sort: display.sort)
    }

    /// A cross-ref chip on the Board opens the tagged item's details, one the
    /// search hides too. One the board doesn't hold gets a toast, as in the
    /// List, and an open panel stays.
    private func openTagged(_ tag: String) {
        guard let item = OpenBoardItem(tag: tag, in: wholeBoard) else {
            setToast("#\(tag) isn't on the Board. It may be in the List or archived.")
            return
        }
        if let why = panel.staysBecause { return setToast(why) }
        panel.item = item
    }

    /// A write from `item`'s details panel, on the List's own path.
    private func handleBoardOp(_ op: WriteOp, lineNumber: Int?, from item: OpenBoardItem) async throws {
        try await panel.perform(op, from: item, board: { wholeBoard }) {
            try await handleOp(op, lineNumber: lineNumber)
        } report: { error in
            // The window's own problem card: it is there on every page, so a
            // save that fails after the reader went elsewhere still says so.
            // An open panel covers it, so that one gets a toast as well.
            let problem = WriteProblem.from(error, action: "save your change to “\(item.task.plainSubject)”")
            vaultUndo.problem = problem
            if panel.item != nil { setToast("\(problem.title). \(problem.message)", seconds: 10) }
        }
    }

    // MARK: - Content

    @ViewBuilder
    private var listContent: some View {
        ScrollViewReader { proxy in
            scrollingList
                .environment(\.revealTaggedTask, StableAction { revealTagged($0, proxy: proxy) })
                .environment(\.taskRowAppeared, StableAction { id in
                    guard id == pendingScrollID else { return }
                    pendingScrollID = nil
                    scroll(to: id, proxy: proxy)
                })
                .environment(\.highlightedTaskID, highlightedTaskID)
                .environment(\.actionItemsKeyboard, keyboardContext)
                .environment(\.cardClickFocus, clickFocus)
                .onAppear { clickFocus.start() }
                .onDisappear { clickFocus.stop() }
                .onPreferenceChange(CommentEditorFocusedKey.self) { focused in
                    // A comment sent or cancelled takes its editor (and the
                    // focus) away: hand the keys back to the list unless
                    // another field took them.
                    if commentEditorFocused, !focused, !searchFocused { listFocused = true }
                    commentEditorFocused = focused
                }
                // The list takes keyboard focus (a click on a card, or opening
                // the page) so the arrows move the current card rather than
                // scroll; the current card rings while it has the keys (T4).
                .dsFocusContainer($listFocused, showsCursor: listOwnsKeys)
                // Each handler acts only while the list itself has focus, never
                // for keys typed into a comment editor or left over by a
                // focused button inside it (`listOwnsKeys`).
                .keyboardListNavigation(
                    when: listOwnsKeys,
                    ids: { stops },
                    selection: $cursorTaskID,
                    announce: { id in announcement(for: id) }
                ) { id in
                    scroll(to: id, proxy: proxy, anchor: nil)
                }
                .onKeyPress(keys: [.return, .space], phases: .down) { press in
                    guard listOwnsKeys, press.modifiers.isEmpty, let id = cursorTaskID else { return .ignored }
                    if let section = page.sections.first(where: { $0.id == id }) {
                        // A section's header line is current: open or fold it.
                        withMotion(.easeInOut(duration: 0.15)) { folding.toggle(section, ask: ask) }
                    } else {
                        toggleRequest = .init(id: id, serial: (toggleRequest?.serial ?? 0) + 1)
                    }
                    return .handled
                }
                .onKeyPress(.escape) {
                    guard listOwnsKeys, cursorTaskID != nil else { return .ignored }
                    cursorTaskID = nil
                    return .handled
                }
                // Only when nothing holds the keys (the app just opened):
                // arriving from the sidebar leaves them there.
                .dsFocusOnAppear($listFocused)
        }
    }

    private var listOwnsKeys: Bool {
        ActionItemsKeyboardContext.listOwnsKeys(listFocused: listFocused, commentEditorFocused: commentEditorFocused)
    }

    private var keyboardContext: ActionItemsKeyboardContext {
        ActionItemsKeyboardContext(
            cursorID: cursorTaskID,
            ringID: KeyboardListNavigation.ringed(cursorTaskID, in: stops),
            commitKeyFree: !commentEditorFocused && !searchFocused,
            toggleRequest: toggleRequest,
            focusCard: StableAction { id in
                clickFocus.clicked(id, setCursor: { cursorTaskID = $0 }, focusList: { listFocused = true })
            },
            takeKeys: StableAction { id in
                cursorTaskID = id
                listFocused = true
            })
    }

    /// Keep the current card on screen after a write or a new search: the
    /// same card if it's still drawn, else the one now in its place.
    ///
    /// The arrow keys walk the open sections only. When the reader folds the
    /// section the current card is in (`lettingGoOfFolded`), no card is
    /// current afterwards: the one "now in its place" would be a card they
    /// never chose.
    private func reconcileCursor(lettingGoOfFolded: Bool = false) {
        let previous = navigableRows
        guard isLoaded else {
            navigableRows = []
            stops = []
            cursorTaskID = nil
            return
        }
        navigableRows = ActionItemsKeyboardContext.navigableRows(in: openSections, windows: windows)
        stops = ActionItemsKeyboardContext.stops(
            in: ListFolding.drawn(page.sections), folding: folding, ask: ask, windows: windows)
        // A card still drawn, or a header line: the cursor stays put.
        guard let cursor = cursorTaskID, !stops.contains(cursor) else { return }
        if lettingGoOfFolded {
            cursorTaskID = nil
            return
        }
        cursorTaskID = ActionItemsKeyboardContext.reconcile(cursor: cursor, previous: previous, rows: navigableRows)
    }

    /// What VoiceOver hears when the arrow keys land on `id`: a card's title,
    /// or a section's name and whether it is open.
    private func announcement(for id: UUID) -> String? {
        if let row = navigableRows.first(where: { $0.id == id }) {
            return ActionItemsParser.plainSubject(row.subject)
        }
        guard let section = page.sections.first(where: { $0.id == id }) else { return nil }
        let state = folding.isOpen(section, ask: ask) ? "expanded" : "collapsed"
        return "\(page.title(for: section)), section, \(state)"
    }

    /// What the reader is asking the list for: the search.
    private var ask: ListFolding.Ask {
        ListFolding.Ask(search: search.trimmingCharacters(in: .whitespaces))
    }

    /// The sections whose rows are on screen: drawn, and open.
    private var openSections: [ActionSection] {
        folding.openSections(in: page.sections, ask: ask)
    }

    /// Builds the page from the file as it is now, then brings the copy
    /// selection and the keyboard's current card in line with it.
    private func rebuild() {
        if case .loaded(let doc) = docService.state {
            page = ActionItemsPage.build(
                sections: doc.sections, search: search, dismissed: dismissed,
                sort: display.sort, fileDate: doc.date)
            columns = ActionBoardColumn.board(from: doc.sections, search: search, sort: display.sort)
        } else {
            page = ActionItemsPage()
            columns = []
        }
        if panel.item != nil { panel.follow(in: ask.isSearching ? wholeBoard : columns) }
        // "Also urgent" folds; Urgent on a day without picks does not.
        if folding.alsoUrgent != page.alsoUrgent { folding.alsoUrgent = page.alsoUrgent }
        reconcileSelection()
        reconcileCursor()
    }

    @ViewBuilder
    private var scrollingList: some View {
        ScrollView {
            // Deliberately VStack, not LazyVStack (#83). A lazy stack estimates
            // content height from the items it has realized; that estimate sets
            // the scroll metrics, which set the visible rect, which decides what
            // realizes next. Through this modifier chain the estimate never
            // settles, so scrolling pins the main thread at 100% CPU forever. A
            // day's action items is a bounded list the parser has already fully
            // materialized, so laziness bought nothing here anyway.
            documentState { loadedContent($0) }
                .frame(maxWidth: 1040, alignment: .leading)
                .padding(.horizontal, 42)
                .padding(.top, 28)
                .padding(.bottom, 64)
                .frame(maxWidth: .infinity, alignment: .center)
        }
        .scrollIndicators(.visible)
    }

    /// Both views' page column: the loaded file, or what stands in for it.
    private func documentState<Loaded: View>(
        @ViewBuilder loaded: (ActionItemsDocument) -> Loaded
    ) -> some View {
        VStack(alignment: .leading, spacing: 0) {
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
                loaded(doc)
            }
        }
    }

    private var noMatches: some View {
        Text("No action items match “\(ask.search)”.")
            .dsFont(.body, .serif)
            .foregroundStyle(DS.Ink.p3)
            .padding(.top, 20)
    }

    /// The Board holds less than the List, so nothing here isn't nothing there.
    private var noBoardMatches: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text("No action items on the Board match “\(ask.search)”.")
                .dsFont(.body, .serif)
                .foregroundStyle(DS.Ink.p3)
            Button("Look in the List") { displayProfile.currentView = .list }
                .buttonStyle(.ds(.link, size: .small))
        }
        .padding(.top, 20)
    }

    /// The List: dateline → the run's notes → the page's sections
    /// (`ActionItemsPage`), top to bottom.
    ///
    /// The page opens short (`ListFolding`): Focus is drawn with Scout's picks
    /// as rows, every other section is one header line that opens on a click
    /// or Return, and a section with nothing under its header is left out.
    @ViewBuilder
    private func loadedContent(_ doc: ActionItemsDocument) -> some View {
        dateline
        if !doc.preamble.isEmpty {
            preamble(doc.preamble)
        }
        let drawn = ListFolding.drawn(page.sections)
        let ask = self.ask
        ForEach(drawn) { section in
            SectionView(
                section: section,
                displayedDate: displayedDate,
                scoutDirectory: scoutDirectory,
                selection: isSelecting ? $selectedTaskIDs : nil,
                window: window(for: section),
                onShowMore: { showMore(in: section) },
                onShowAll: { showAll(in: section) },
                onOp: handleOp,
                density: display.density,
                fields: display.fields,
                kinds: page.kinds,
                isOpen: folding.isOpen(section, ask: ask),
                onToggle: folding.neverFolds(section) ? nil : { folding.toggle(section, ask: ask) },
                ask: ask,
                title: page.title(for: section),
                focusLines: page.focusLines,
                states: page.states,
                onDismissEntry: dismissEntryAction
            )
        }
        if ask.isSearching, !ListFolding.holdsTasks(drawn) {
            noMatches
        } else if drawn.isEmpty, ListFolding.drawn(doc.sections).isEmpty {
            // Only for a file that is loaded and really holds nothing: never
            // while the day's file is still being read.
            Text("Nothing is on the list for this day.")
                .dsFont(.body, .serif)
                .foregroundStyle(DS.Ink.p3)
                .padding(.top, 20)
        }
    }

    private func window(for section: ActionSection) -> TaskWindow {
        windows[section.id] ?? TaskWindow()
    }

    private func showMore(in section: ActionSection) {
        windows[section.id, default: TaskWindow()].showMore()
        reconcileSelection()
    }

    /// Pass the section as drawn, the one the row counted. Under a search the
    /// whole section can hold hundreds more rows, which would all be built
    /// once the search clears (`TaskWindow.showAll` caps that as well).
    private func showAll(in section: ActionSection) {
        windows[section.id, default: TaskWindow()].showAll(in: section.tasks)
        reconcileSelection()
    }

    // MARK: - Inbox and Loose ends

    /// Closing an entry runs `scoutctl action-items`, so it needs an engine
    /// that has the command and the page's engine check to pass: the same
    /// switch that turns Done and Snooze off.
    static func entryWritesAllowed(engineSupports: Bool, writesEnabled: Bool) -> Bool {
        engineSupports && writesEnabled
    }

    private var dismissEntryAction: ((SideEntry) -> Void)? {
        Self.entryWritesAllowed(engineSupports: canDismissEntries, writesEnabled: Self.writesEnabled(envCheck.result))
            ? { dismissEntry($0) } : nil
    }

    /// Closes an Inbox or Loose ends entry. It leaves the list at once; Edit ▸
    /// Undo brings it back when the engine reports the change it made.
    private func dismissEntry(_ entry: SideEntry) {
        dismissed.insert(entry.key)
        let op = BoardWriteOp.dismiss(key: entry.key)
        let writer = writerBox.boardWriter
        let directory = actionItemsDirectory
        Task {
            do {
                let result = try await writer.submit(op)
                dismissed = DismissedFileLoader.load(from: directory)
                if let why = result.undoUnavailable { vaultUndo.noteNotUndoable(op.actionName, why) }
                if let change = result.change {
                    vaultUndo.register(
                        .restoring(change) { change, direction in try await writer.restore(change, direction) },
                        with: undoManager
                    ) { dismissed = DismissedFileLoader.load(from: directory) }
                }
            } catch {
                dismissed = DismissedFileLoader.load(from: directory)
                setToast(op.failureMessage(for: error))
            }
        }
    }

    /// Reopening moves a task out of the Done list and back to its own row,
    /// which can sit past its section's window (row 400 of To Do, say). Grow
    /// that window so the task lands somewhere visible instead of vanishing
    /// into "N not shown".
    private func revealReopened(subject: String, shortPrefix: String?) {
        // The reparse has landed but `onChange` has not rebuilt the page yet,
        // and the task's row depends on it.
        rebuild()
        if let target = ActionBoardColumn.reopened(in: columns, subject: subject, shortPrefix: shortPrefix) {
            boardWindows[target.kind, default: TaskWindow()].reveal(target.index)
        }
        guard isLoaded,
              let target = ActionItemsLayout.revealTarget(
                  in: page.sections, subject: subject, shortPrefix: shortPrefix)
        else { return }
        // Its section may be a folded header line: open it, or the task
        // would leave the Done list and show up nowhere.
        folding.open(target.section)
        windows[target.section, default: TaskWindow()].reveal(target.index)
        reconcileSelection()
    }

    /// A cross-ref chip (`#TAG`): open the tagged row's section if it is
    /// folded, page the row in if the section's window hasn't built it yet,
    /// scroll to it, and outline it for a moment (Raven-Scout/Scout#295); the
    /// card opens too (`TaskCardView`). A row the page doesn't show — done,
    /// archived, hidden by the search, or not in today's file — gets a toast.
    private func revealTagged(_ tag: String, proxy: ScrollViewProxy) {
        guard isLoaded, let found = CrossRefLocator.locate(tag: tag, in: page.sections) else {
            setToast("#\(tag) isn't in the list. It may be done, archived, or hidden by the search.")
            return
        }
        let section = page.sections.first { $0.id == found.sectionID }
        // Built means on screen now: in an open section, inside its window.
        let built = section.map { section in
            folding.isOpen(section, ask: ask)
                && window(for: section).visible(section.tasks).contains { $0.id == found.taskID }
        } ?? false
        folding.open(found.sectionID)
        highlightedTaskID = found.taskID
        if built {
            scroll(to: found.taskID, proxy: proxy)
        } else {
            // Page the row in; its onAppear scrolls once it exists.
            pendingScrollID = found.taskID
            windows[found.sectionID, default: TaskWindow()].reveal(found.index)
            reconcileSelection()
        }
        highlightTask?.cancel()
        highlightTask = Task {
            try? await Task.sleep(for: .seconds(2))
            guard !Task.isCancelled else { return }
            highlightedTaskID = nil
        }
    }

    /// `anchor: nil` scrolls only as far as it takes to show the row, as the
    /// arrow keys want; a cross-ref jump centres it.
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

    // MARK: - Dateline (big serif header + the List / Board switch)

    private var dateline: some View {
        HStack(alignment: .firstTextBaseline, spacing: 14) {
            Text(longDate(displayedDate))
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
            Spacer(minLength: 0)
            EditorialSegmentedControl(
                selection: viewSwitch,
                options: ActionItemsViewMode.offeredCases.map { ($0.displayName, $0) },
                accessibilityLabel: "View")
        }
        .padding(.bottom, 16)
        .overlay(alignment: .bottom) { EditorialRule() }
        .padding(.bottom, 22)
    }

    /// For this session only: Settings ▸ Action Items ▸ Default view is what
    /// the page opens with next time.
    private var viewSwitch: Binding<ActionItemsViewMode> {
        Binding(get: { displayProfile.currentView.offered }, set: { displayProfile.currentView = $0 })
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
            ? Problem.engineTooOld("Action Items", details: details)
            : Problem.engineUnavailable("Action Items", details: details)
        problem.impact = "You can read your action items, but marking them done, snoozing and commenting are turned off until it works."
        return problem
    }

    /// Whether the card controls that save (Done, Snooze, Reopen, comments)
    /// are on. Off exactly when the banner above says they are.
    static func writesEnabled(_ result: ActionItemsEnvironmentResult) -> Bool { result.ok }

    /// What a day with no file says. Plainly that there is no list, and why
    /// that is expected, never "nothing to do": no list is not an empty list.
    static func missingDayText(day: String, isFuture: Bool, isToday: Bool) -> String {
        if isFuture {
            return "There is no list for \(day) yet. Scout writes each day's list that morning. Anything you snooze to this day will be on it."
        }
        if isToday {
            return "Scout hasn't written today's list yet. It does that on its first run of the day."
        }
        return "There is no list for \(day). Scout didn't run that day, or its list has been archived."
    }

    private func missingState(url: URL) -> some View {
        let isFuture = displayedDate > Self.today()
        let isToday = Calendar.current.isDate(displayedDate, inSameDayAs: Self.today())
        return VStack(spacing: 14) {
            Image(systemName: isFuture ? "calendar" : "calendar.badge.exclamationmark")
                .font(DS.symbol(26))
                .foregroundStyle(DS.Ink.p3)
            Text(Self.missingDayText(day: shortDate(displayedDate), isFuture: isFuture, isToday: isToday))
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p2)
                .multilineTextAlignment(.center)
                .frame(maxWidth: 440)
            HStack(spacing: 10) {
                if let prev = Calendar(identifier: .iso8601).date(byAdding: .day, value: -1, to: displayedDate) {
                    Button("Previous day") { displayedDate = prev }
                        .buttonStyle(.dsSecondary)
                }
                if !Calendar.current.isDate(displayedDate, inSameDayAs: Self.today()) {
                    Button("Today") { displayedDate = Self.today() }
                        .buttonStyle(.dsSecondary)
                }
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(.top, 80)
    }

    // MARK: - Date formatting

    private func longDate(_ d: Date) -> String {
        let fmt = DateFormatter()
        fmt.dateFormat = "EEEE, MMMM d"
        fmt.timeZone = .current
        return fmt.string(from: d)
    }

    private func shortDate(_ d: Date) -> String {
        let fmt = DateFormatter(); fmt.dateStyle = .medium
        fmt.timeZone = .current
        return fmt.string(from: d)
    }

    // MARK: - Actions

    private func handleOp(_ op: WriteOp, lineNumber: Int?) async throws {
        // The cards' controls are off already; this catches any path that
        // still reaches a write while the check fails.
        guard Self.writesEnabled(envCheck.result) else { throw ActionItemsWritesOffError() }
        let writer = writerBox.writer
        let date = displayedDate
        do {
            let result = try await writer.submit(op, displayedDate: date, shownDigest: docService.shownDigest)
            await docService.reparseCurrent()
            if case .reopen(let subject, let shortPrefix) = op {
                revealReopened(subject: subject, shortPrefix: shortPrefix)
            }
            if let step = Self.undoStep(for: op, result: result, writer: writer, date: date,
                                        writesEnabled: { [envCheck] in Self.writesEnabled(envCheck.result) }) {
                vaultUndo.register(step, with: undoManager) { [docService] in
                    await docService.reparseCurrent()
                }
            } else if let why = result.undoUnavailable {
                vaultUndo.noteNotUndoable(op.actionName, why)
            }
        } catch let err as ActionItemsWriterError {
            // Whatever happened, show what's in the file now (C10).
            await docService.reparseCurrent()
            if case .cliNonZeroExit(_, _, let kind) = err, kind == .environment {
                await MainActor.run { setToast("Couldn't save: Scout's engine isn't working. See Settings ▸ Engine.") }
            }
            throw err
        }
    }

    /// How a completed write is undone: the engine's inverse when the op has
    /// one (mark done ↔ reopen, by `[#TAG]`), otherwise restoring the day
    /// file's bytes. nil when the write changed nothing.
    ///
    /// The engine inverse is a `scoutctl action-items` write like any other,
    /// so it asks `writesEnabled` at the moment of undo or redo and refuses
    /// while the engine check fails (R2). A byte restore doesn't run the
    /// engine and isn't gated.
    static func undoStep(for op: WriteOp, result: WriteResult, writer: ActionItemsWriter, date: Date,
                         writesEnabled: @escaping @MainActor () -> Bool = { true }) -> UndoStep? {
        if let inverse = op.inverse {
            return UndoStep(
                actionName: op.actionName,
                undo: {
                    guard writesEnabled() else { throw ActionItemsWritesOffError() }
                    _ = try await writer.submit(inverse, displayedDate: date)
                },
                redo: {
                    guard writesEnabled() else { throw ActionItemsWritesOffError() }
                    _ = try await writer.submit(op, displayedDate: date)
                }
            )
        }
        guard let change = result.change else { return nil }
        return .restoring(change) { change, direction in try await writer.restore(change, direction) }
    }

    private func setToast(_ text: String, seconds: Double = 4) {
        if reduceMotion {
            toast = text
        } else {
            withAnimation(.easeOut(duration: 0.18)) { toast = text }
        }
        // Cancel the previous dismiss timer: a text-equality guard alone lets
        // an earlier identical toast's sleeper dismiss this one early.
        toastTask?.cancel()
        toastTask = Task {
            try? await Task.sleep(for: .seconds(seconds))
            guard !Task.isCancelled else { return }
            await MainActor.run {
                if reduceMotion {
                    toast = nil
                } else {
                    withAnimation(.easeIn(duration: 0.15)) { toast = nil }
                }
            }
        }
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
                // Named by an icon-only Label's title, not `.accessibilityLabel`: on
                // macOS 27 that modifier left a menu button reading its symbol's own
                // name as its label (#1024).
                Label("Copy format", systemImage: "chevron.down").labelStyle(.iconOnly)
                    .frame(width: 22, height: 22)
            }
            .menuStyle(.borderlessButton)
            .menuIndicator(.hidden)
            .disabled(selectedTaskIDs.isEmpty)
            .help("Choose a concise or Markdown copy format")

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
        guard isLoaded else { return [] }
        return ActionItemsLayout.selectableRows(in: openSections, windows: windows)
    }

    /// Every task the search leaves visible in an open section, including
    /// the Done list once it is opened (it shows all its rows) — the widest
    /// set a selection is allowed to reference.
    private var visibleTaskIDs: Set<UUID> {
        guard isLoaded else { return [] }
        return Set(ActionItemsLayout.shownRows(in: openSections, windows: windows).map(\.id))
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
    /// search) — keeps the bar's count honest and the copy WYSIWYG.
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
        setToast("Copied \(tasks.count) action item\(tasks.count == 1 ? "" : "s") as \(format.label.lowercased()).")
    }

    private func load() {
        Task { await docService.load(date: displayedDate) }
    }

    private func docServiceExpectedURL() -> URL {
        docService.url(for: displayedDate)
    }

    private var display: ActionItemsDisplay { displayProfile.profile.actionItems }

    /// Start of *today* in the user's local timezone — matching the engine's
    /// daily-file naming (#46). Formerly hardcoded to Eastern.
    private static func today() -> Date {
        ActionItemsDay.today()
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

private struct ActionItemsSavingKey: EnvironmentKey {
    static let defaultValue = false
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

    /// Whether the Board's details panel around this card is saving. Send,
    /// Done, Snooze and the like are off until it returns; unlike
    /// `actionItemsWritesEnabled`, an open comment box still takes typing.
    /// Always false in the List, whose writes queue.
    var actionItemsSaving: Bool {
        get { self[ActionItemsSavingKey.self] }
        set { self[ActionItemsSavingKey.self] = newValue }
    }
}
