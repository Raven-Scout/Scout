import SwiftUI
import AppKit

/// Knowledge Base tab: a place to read what Scout knows, over
/// `~/Scout/knowledge-base/`. Left is the one search box over the tree;
/// center shows the selected note to read and comment on, with what links
/// to it at its foot, or, with none open, what Scout wrote lately
/// (`KBOverviewView`). Notes are edited in Obsidian: the page offers no
/// new note, rename or delete. A comment or a small fix in place goes
/// through `KnowledgeBaseFileWriter` (atomic + git-committed).
struct KnowledgeBaseView: View {
    @EnvironmentObject var service: KnowledgeBaseService
    @EnvironmentObject var writerBox: KnowledgeBaseWriterBox
    /// A note another tab asked for (`AppState.requestOpenKBNote`), opened
    /// once the index is built, then cleared.
    var pendingNote: Binding<String?> = .constant(nil)
    /// The path of a note whose connections another tab asked for
    /// (`AppState.requestKBConnections`), mapped once the index is built, then
    /// cleared.
    var pendingConnections: Binding<String?> = .constant(nil)
    /// A tag another tab asked to search for (`AppState.requestKBTag`), then
    /// cleared.
    var pendingTag: Binding<String?> = .constant(nil)
    /// Privacy labels for the tree's lock badge (#453); nil shows no badges.
    var privacy: KBPrivacyLabelService? = nil
    /// Opens the Lab tab, from a Lab page's read-only notice (`KBLabPages`).
    var openLab: (() -> Void)? = nil
    /// The Lab threads that rest on each note, by its path (`LabService.uses`).
    var labUses: [String: [LabUse]] = [:]
    /// Opens a thread in the Lab, from a note's "Used in the Lab".
    var openLabThread: ((String) -> Void)? = nil

    /// The open note. The service holds it (and the open folders), so
    /// leaving the page and coming back shows what was left.
    private var selectedPath: String? {
        get { service.selectedPath }
        nonmutating set { service.selectedPath = newValue }
    }
    /// The note the overview map should select (a note's "Connections").
    @State private var mapFocus: String? = nil
    /// With `mapFocus`: the map shows only it and its linked notes.
    @State private var mapFocusConnections = false
    /// This visit to the page: the view is rebuilt each time the page is
    /// picked, so a new one each time (`KBChangesService.look`).
    @State private var visit = UUID()
    /// The page's one search box; its hits follow the tree as well as the query.
    @StateObject private var search = KBNoteSearch()
    @FocusState private var searchFocused: Bool
    /// What leaving a note does: go to the overview at once. A fix still
    /// open in the note saves itself as the note closes.
    private func requestOverview() { selectedPath = nil }

    /// The tree's width.
    static let treeWidth: CGFloat = 268
    /// The narrowest the note reader gets beside the tree, at the window's
    /// minimum size.
    static let minEditorWidth: CGFloat = 380

    private var selectedNode: KBNode? {
        guard let selectedPath else { return nil }
        return Self.findNode(path: selectedPath, in: service.tree)
    }

    var body: some View {
        HStack(spacing: 0) {
            leftPane.frame(width: Self.treeWidth)
            divider
            centerPane.frame(maxWidth: .infinity, maxHeight: .infinity)
        }
        // ⇧⌘F searches every note from anywhere on the page; ⌘F does too
        // until a note is open, when it finds in that note instead (UI audit
        // #77; `KBEditorView` binds it then).
        .background {
            Group {
                Button("Search Notes") { searchFocused = true }
                    .keyboardShortcut(AppShortcut.searchNotes)
                if selectedNode?.isEditable != true {
                    Button("Find") { searchFocused = true }
                        .keyboardShortcut(AppShortcut.find)
                }
            }
            .frame(width: 0, height: 0)
            .opacity(0)
            .accessibilityHidden(true)
        }
        // In-app wikilink navigation for every pane (editor, backlink excerpts,
        // search snippets): resolve against the index, fall back to the default
        // Linear/Obsidian opening when the target isn't a KB note.
        .environment(\.kbWikilinkHandler, { target in
            if let path = service.resolveWikilink(target) {
                navigate(toPath: path)
                return true
            }
            return false
        })
        // Clicking a [#TAG] chip searches the KB for that tag: drive the same
        // search field a typed query uses, so the query is visible, the results
        // list is the familiar one, and clearing it returns to the tree.
        .environment(\.kbTagHandler, { tag in searchTag(tag) })
        .onAppear {
            search.attach(service)
            // With no note open the page starts on what changed, never the map.
            service.pageOpened()
            // A return to a tree already loaded and watched reads nothing.
            service.load()
            openPendingNote()
            openPendingConnections()
            openPendingTag()
        }
        .onChange(of: service.state) { _, _ in
            openPendingNote()
            openPendingConnections()
        }
        .onChange(of: pendingNote.wrappedValue) { _, _ in openPendingNote() }
        .onChange(of: pendingConnections.wrappedValue) { _, _ in openPendingConnections() }
        .onChange(of: pendingTag.wrappedValue) { _, _ in openPendingTag() }
        // A request still waiting on the index when the user leaves is
        // dropped, so it can't fire on some later visit.
        .onDisappear {
            pendingNote.wrappedValue = nil
            pendingConnections.wrappedValue = nil
            pendingTag.wrappedValue = nil
        }
    }

    /// Whether the tree shows its loading state: the first scan hasn't
    /// landed yet. A rescan of a tree already on screen keeps the tree, so
    /// it never blanks (UI audit #76).
    nonisolated static func showsLoading(_ state: KnowledgeBaseService.State, treeIsEmpty: Bool) -> Bool {
        switch state {
        case .idle, .loading: return treeIsEmpty
        default: return false
        }
    }

    /// The loading state the tree and the overview show while the first
    /// scan runs, instead of a blank pane or "0 notes".
    struct LoadingState: View {
        var body: some View {
            VStack(spacing: 10) {
                ProgressView().controlSize(.small)
                Text("Loading notes…").font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .accessibilityElement(children: .combine)
            .accessibilityLabel("Loading notes")
        }
    }

    private var divider: some View { Rectangle().fill(DS.Rule.soft).frame(width: 0.5) }

    // MARK: - Left pane

    private var leftPane: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text("Knowledge Base")
                    .dsFont(.headline, .serif, weight: .semibold).foregroundStyle(DS.Ink.p1)
                    .glossaryHelp(.knowledgeBase)
                Spacer()
                if selectedPath != nil {
                    Button { requestOverview() } label: {
                        Image(systemName: "house").font(DS.font(.caption, weight: .semibold))
                            .foregroundStyle(DS.Ink.p3)
                    }
                    .buttonStyle(.plainHit).help("Back to overview")
                    .accessibilityLabel("Back to overview")
                }
            }
            .padding(.horizontal, 14).padding(.top, 14).padding(.bottom, 8)

            searchField
                .padding(.horizontal, 12).padding(.bottom, 8)

            EditorialRule()

            if search.query.isEmpty {
                treeOrState
            } else {
                searchResults
            }
        }
        .background(
            LinearGradient(colors: [DS.Paper.sunk, DS.Paper.base],
                           startPoint: .leading, endPoint: .trailing)
        )
    }

    private var searchField: some View {
        HStack(spacing: 6) {
            Image(systemName: "magnifyingglass").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4)
            TextField("Find a note or search…", text: $search.query)
                .textFieldStyle(.plain).font(DS.font(.label)).foregroundStyle(DS.Ink.p1)
                .focused($searchFocused)
                // Return opens the first hit: a name typed whole opens its note.
                .onSubmit { if let first = search.hits.first { navigate(toPath: first.path) } }
                .help(ShortcutLabel.help("Find a note by name, or search every note's text", AppShortcut.searchNotes))
            if !search.query.isEmpty {
                Button { search.query = "" } label: {
                    Image(systemName: "xmark.circle.fill").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4)
                }.buttonStyle(.plain)
                .accessibilityLabel("Clear search")
            }
        }
        .padding(.horizontal, 10).padding(.vertical, 6)
        .neumorphicPressed(cornerRadius: 7)
    }

    @ViewBuilder
    private var treeOrState: some View {
        switch service.state {
        case .idle, .loading:
            // The first scan runs off the main actor: say so rather than
            // flashing "Empty knowledge base" before it lands. A rescan keeps
            // the tree already on screen.
            if Self.showsLoading(service.state, treeIsEmpty: service.tree.isEmpty) {
                LoadingState()
            } else {
                tree
            }
        case .missing:
            emptyState(icon: "folder.badge.questionmark",
                       title: "No knowledge base",
                       detail: "Expected \(service.kbDirectory.path). Setting up the Scout folder creates it: see Settings ▸ Engine — or, for an engine managed in Claude Code, run scoutctl setup in Terminal.")
        case .failed(let msg):
            emptyState(icon: "exclamationmark.triangle", title: "Couldn't read the knowledge base", detail: msg)
        case .loaded:
            if service.tree.isEmpty {
                emptyState(icon: "doc.text", title: "Empty knowledge base",
                           detail: "No notes yet. Scout adds them as it runs.")
            } else {
                tree
            }
        }
    }

    @ViewBuilder
    private var tree: some View {
        if let privacy {
            KBBadgedTreeView(service: service, privacy: privacy,
                             selectedPath: $service.selectedPath, expanded: $service.expanded)
        } else {
            KBTreeView(nodes: service.browseTree, selectedPath: $service.selectedPath,
                       expanded: $service.expanded)
        }
    }

    /// What the search box found: a sentence when there's something to say
    /// (too short, nothing, or only Scout's records), the owner's notes, then
    /// Scout's records under their own heading.
    private var searchResults: some View {
        let results = search.results
        return ScrollView {
            LazyVStack(alignment: .leading, spacing: 1) {
                if let message = results.message {
                    Text(message)
                        .font(DS.font(.label)).foregroundStyle(DS.Ink.p4)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.horizontal, 12).padding(.vertical, 10)
                }
                ForEach(results.notes) { hit in hitRow(hit) }
                if !results.records.isEmpty {
                    Text(KBSearchResults.recordsHeading)
                        .font(DS.font(.caption2, weight: .semibold)).foregroundStyle(DS.Ink.p4)
                        .padding(.horizontal, 10).padding(.top, results.notes.isEmpty ? 2 : 12).padding(.bottom, 4)
                        .accessibilityAddTraits(.isHeader)
                    ForEach(results.records) { hit in hitRow(hit) }
                }
            }
            .padding(.horizontal, 8).padding(.vertical, 8)
        }
    }

    /// One hit: its name, where it lives, and its first paragraph (or, for
    /// a note found by its text, the line that matched).
    private func hitRow(_ hit: KBSearchHit) -> some View {
        Button { navigate(toPath: hit.path) } label: {
            VStack(alignment: .leading, spacing: 2) {
                Text(hit.name).font(DS.font(.label, weight: .medium)).foregroundStyle(DS.Ink.p1)
                Text(KBSearchHit.place(hit.path)).font(DS.font(.caption2)).foregroundStyle(DS.Ink.p4).lineLimit(1)
                    .truncationMode(.middle)
                if !hit.snippet.isEmpty {
                    // Plain text: a snippet is a cut of a note (table pipes, `**`), inside a button.
                    Text(PlainText.strippingMarkdown(hit.snippet))
                        .font(DS.font(.caption2)).foregroundStyle(DS.Ink.p3)
                        .lineLimit(2).multilineTextAlignment(.leading)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.horizontal, 10).padding(.vertical, 6)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plainHit)
    }

    // MARK: - Center pane

    @ViewBuilder
    private var centerPane: some View {
        if let node = selectedNode, node.isEditable {
            KBEditorView(
                node: node,
                service: service,
                writer: writerBox.writer,
                onOverview: { requestOverview() },
                onOpenLab: openLab,
                onConnections: { path in showConnections(of: path) },
                onNavigate: { navigate(toPath: $0) },
                privacy: privacy,
                changes: privacy?.changes,
                labUses: labUses[node.relativePath] ?? [],
                onOpenLabThread: openLabThread
            )
            .id(node.id)
        } else {
            KBOverviewView(service: service, onNavigate: { navigate(toPath: $0) }, mapFocus: mapFocus,
                           mapFocusConnections: mapFocusConnections,
                           changes: privacy?.changes, visit: visit)
        }
    }

    private func emptyState(icon: String, title: String, detail: String) -> some View {
        VStack(spacing: 10) {
            Image(systemName: icon).font(DS.symbol(30)).foregroundStyle(DS.Ink.p4)
            Text(title).dsFont(.headline, .serif, weight: .semibold).foregroundStyle(DS.Ink.p2)
            Text(detail).font(DS.font(.label)).foregroundStyle(DS.Ink.p4)
                .multilineTextAlignment(.center).frame(maxWidth: 320)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity)
        .padding(24)
    }

    // MARK: - Actions

    /// Shows the requested note's connections when the index can say where it
    /// is. A note that has gone since leaves the page on its overview.
    private func openPendingConnections() {
        guard let target = pendingConnections.wrappedValue else { return }
        switch KBNoteRequest.outcome(target: target, state: service.state, resolve: service.resolveWikilink) {
        case .wait: return
        case .open(let path): showConnections(of: path)
        case .fallback: break
        }
        pendingConnections.wrappedValue = nil
    }

    private func searchTag(_ tag: String) { search.query = "#\(tag)" }

    /// Searches for the requested tag. It needs no wait: the hits follow the index.
    private func openPendingTag() {
        guard let tag = pendingTag.wrappedValue else { return }
        searchTag(tag)
        pendingTag.wrappedValue = nil
    }

    /// Opens the requested note when the index can say where it is; a note
    /// the KB can't resolve opens in Obsidian, as entity chips used to.
    private func openPendingNote() {
        guard let target = pendingNote.wrappedValue else { return }
        switch KBNoteRequest.outcome(target: target, state: service.state, resolve: service.resolveWikilink) {
        case .wait:
            return
        case .open(let path):
            navigate(toPath: path)
        case .fallback:
            if let url = KBNoteRequest.fallbackURL(for: target) { NSWorkspace.shared.open(url) }
        }
        pendingNote.wrappedValue = nil
    }

    /// Select a note by path, opening the rows that hold it (its folders
    /// and, for one of Scout's records, that group) and clearing search.
    private func navigate(toPath path: String) {
        service.open(path)
        search.query = ""
        // A "Connections" request is spent once you move on to a note.
        mapFocus = nil
        mapFocusConnections = false
    }

    /// A note's "Connections": the map, on that note and the notes linked
    /// to or from it.
    private func showConnections(of path: String) {
        mapFocus = path
        mapFocusConnections = true
        service.overviewPane = .map
        selectedPath = nil
    }

    // MARK: - Tree helpers

    static func findNode(path: String, in nodes: [KBNode]) -> KBNode? {
        for node in nodes {
            if node.relativePath == path { return node }
            if node.isDirectory, let hit = findNode(path: path, in: node.children) { return hit }
        }
        return nil
    }

}

/// The tree with privacy lock badges. Asks the engine for the labels of the
/// files the tree shows: again after every reparse (an edit may change a label;
/// unchanged files come from the stamp cache) and whenever a folder opens.
private struct KBBadgedTreeView: View {
    @ObservedObject var service: KnowledgeBaseService
    @ObservedObject var privacy: KBPrivacyLabelService
    @Binding var selectedPath: String?
    @Binding var expanded: Set<String>
    @State private var reparses = 0

    private struct RefreshKey: Equatable {
        let paths: [String]
        let reparses: Int
    }

    var body: some View {
        // The rows as drawn: notes inside the closed records group aren't
        // on screen, so their labels aren't asked for.
        let nodes = service.browseTree
        let visible = KBPrivacyLabelService.visibleFiles(in: nodes, expanded: expanded)
        KBTreeView(nodes: nodes, selectedPath: $selectedPath, expanded: $expanded,
                   privatePaths: privacy.privatePaths)
            .onReceive(service.$tree) { _ in reparses &+= 1 }
            .task(id: RefreshKey(paths: visible.map(\.relativePath), reparses: reparses)) {
                await privacy.refresh(visible)
            }
    }
}
