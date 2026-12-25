import SwiftUI
import AppKit
import Combine

/// The center pane: one knowledge-base file, to read. A note is shown
/// rendered; select text to leave Scout a comment, or double-click a
/// paragraph for a small fix. Both save themselves, through
/// `KnowledgeBaseFileWriter` (atomic write + git commit) with a
/// baseline-contents conflict guard, so a concurrent scout-plugin write is
/// surfaced, not clobbered. Real editing is "Open in Obsidian". Other files
/// (`.yaml`) are shown as plain text, read-only.
///
/// Under the note's name, the trust line says whether it is private, who
/// last changed it and why, and when it was last verified, with the
/// comments it holds that Scout hasn't answered yet. "Linked from" sits
/// closed at its foot, and "Connections" opens the map on it.
struct KBEditorView: View {
    let node: KBNode
    @ObservedObject var service: KnowledgeBaseService
    let writer: KnowledgeBaseFileWriter
    /// Called when the user clicks the breadcrumb root: the parent clears
    /// the selection, returning to what changed.
    let onOverview: () -> Void
    /// Opens the Lab tab, from a Lab page's notice (nil: no button).
    var onOpenLab: (() -> Void)? = nil
    /// Opens the map on this note and the notes linked to or from it (nil:
    /// no button).
    var onConnections: ((String) -> Void)? = nil
    /// Opens another note, from "Linked from" (nil: no "Linked from").
    var onNavigate: ((String) -> Void)? = nil
    /// The privacy labels the trust line's lock comes from (nil: none shown).
    var privacy: KBPrivacyLabelService? = nil
    /// What Scout wrote lately, for the trust line's last change (nil: none).
    var changes: KBChangesService? = nil
    /// The Lab threads that rest on this note, as `lab uses` gives them.
    var labUses: [LabUse] = []
    /// Opens one of those threads (nil: no "Used in the Lab" line).
    var onOpenLabThread: ((String) -> Void)? = nil
    /// False while another page is open over the note (`LabReadingPane`).
    var isShown: Bool = true

    @EnvironmentObject private var vaultUndo: VaultUndoController
    @Environment(\.undoManager) private var undoManager

    /// What the page offers for a file: a note takes a comment or a small
    /// fix in place (`canEdit`, so those save); any other file is plain
    /// text, read-only; a Lab page (`KBLabPages`) is read only, with a
    /// notice. Pure, so tests pin it.
    struct Access: Equatable {
        /// Comments, in-place fixes and ticked tasks, each saved at once.
        let canEdit: Bool
        /// The "Lab pages are read-only" notice (`KBLabPages.notice`).
        let showsLabNotice: Bool

        /// `isLabPage`: `KnowledgeBaseService.isLabPage`, the writer's own test.
        static func `for`(isLabPage: Bool, isMarkdown: Bool) -> Access {
            if isLabPage { return Access(canEdit: false, showsLabNotice: true) }
            return Access(canEdit: isMarkdown, showsLabNotice: false)
        }
    }

    @State private var draft: String = ""
    @State private var originalText: String = ""
    /// Text on disk when the file was loaded — the save conflict guard compares
    /// content, not mtime, so coarse filesystem timestamps can't hide a change.
    /// nil = the file was missing/unreadable at load.
    @State private var baselineContents: String? = nil
    /// Disk mtime at load — a cheap trigger for external-change detection (the
    /// content compare confirms before flagging).
    @State private var baselineDate: Date? = nil
    @State private var isSaving = false
    /// A fix or comment was finished while an earlier save was still being
    /// written: save again when that one lands, so nothing finished is left
    /// unsaved (the header has no Save button).
    @State private var saveWanted = false
    @State private var errorMessage: String? = nil
    @State private var showConflict = false
    /// File changed on disk while the user had an edit open.
    @State private var externallyChanged = false
    /// Reload was asked for with an edit open: confirm before discarding.
    @State private var showReloadConfirm = false
    /// The file exists but couldn't be read. The page shows an error with
    /// Retry instead of an empty document, so nothing typed into a blank
    /// stand-in can be saved over the real file.
    @State private var isUnreadable = false
    /// ⌘F in the open note (UI audit #77).
    @StateObject private var find = KBFindController()
    /// "Open in Obsidian" found nothing to open the link.
    @State private var obsidianDidNotOpen = false
    /// The trust line's lock, as the privacy service last said.
    @State private var isPrivate = false
    /// The trust line's last change, from "New and changed".
    @State private var lastChange: KBChangeEntry? = nil

    /// The link the header's "Open in Obsidian" button opens: the note at
    /// its path in the vault. Nil for a file Obsidian doesn't show as a note
    /// (the `.yaml` files), which gets no button.
    nonisolated static func obsidianURL(forRelativePath relativePath: String) -> URL? {
        guard relativePath.lowercased().hasSuffix(".md") else { return nil }
        return LinkSchemePolicy.obsidianOpenURL(file: relativePath)
    }

    private var isDirty: Bool { draft != originalText }

    /// What the conflict alert offers. "Keep my edits" has the cancel role, so
    /// Esc (or closing the alert) never discards work.
    enum ConflictChoice: CaseIterable {
        case overwrite, keepEditing, reload

        var title: String {
            switch self {
            case .overwrite: return "Overwrite"
            case .keepEditing: return "Keep my edits"
            case .reload: return "Discard my edits and reload"
            }
        }

        var role: ButtonRole? {
            switch self {
            case .overwrite, .reload: return .destructive
            case .keepEditing: return .cancel
            }
        }
    }

    /// What a Reload button does. With an edit open it asks first, like the
    /// conflict alert: an edit is never discarded without asking (C1).
    enum ReloadStep: Equatable {
        case reloadNow, confirmDiscard

        static func forReload(isDirty: Bool) -> ReloadStep { isDirty ? .confirmDiscard : .reloadNow }
    }

    /// What every Reload button runs (`requestReload()`): reload at once with
    /// nothing to lose, else only ask. Static so tests drive the same code.
    static func requestReload(isDirty: Bool, reload: () -> Void, askToDiscard: () -> Void) {
        switch ReloadStep.forReload(isDirty: isDirty) {
        case .reloadNow: reload()
        case .confirmDiscard: askToDiscard()
        }
    }

    /// The Reload confirmation's buttons. "Keep Editing" has the cancel role,
    /// so Esc (or closing the alert) never discards work.
    enum ReloadChoice: CaseIterable {
        case keepEditing, discardAndReload

        var title: String {
            switch self {
            case .keepEditing: return "Keep Editing"
            case .discardAndReload: return "Discard Edits and Reload"
            }
        }

        var role: ButtonRole? {
            switch self {
            case .keepEditing: return .cancel
            case .discardAndReload: return .destructive
            }
        }
    }

    /// What the page opens with. Pure, so tests can pin the rules.
    enum LoadResult: Equatable {
        /// The file's text (nil: there is no file), and its date on disk.
        case loaded(text: String?, date: Date?)
        case unreadable
    }

    /// A file that exists but can't be read is never shown as an empty
    /// document.
    static func resolveLoad(diskText: String?, fileExists: Bool, diskDate: Date?) -> LoadResult {
        if diskText == nil && fileExists { return .unreadable }
        return .loaded(text: diskText, date: diskDate)
    }

    private var isMarkdown: Bool { node.ext == "md" }
    /// The writer's own test (`KBLabPages`, through the service's cache), so
    /// a note shown editable is one that saves: a symlink into the Lab reads
    /// as a Lab page here too.
    private var access: Access { .for(isLabPage: service.isLabPage(node.url), isMarkdown: isMarkdown) }
    /// The rendered page is on screen (a `.yaml` file is a text view).
    private var showsReader: Bool { isMarkdown && !isUnreadable }

    var body: some View {
        // The column never asks for more height than it's offered: measured
        // for the split view's minimum size (a near-zero width), a banner
        // wrapped a word per line and asked for 1500-2300 pt, which pushed
        // the whole window's content up under the title bar.
        KBNoteColumnLayout {
            VStack(spacing: 0) {
                header
                EditorialRule()
                if access.showsLabNotice {
                    labPageHint
                } else if externallyChanged {
                    changedOnDiskBanner
                }
                if find.readerBarVisible && showsReader { KBReaderFindBar(controller: find) }
                content
                if isMarkdown, !isUnreadable, let onNavigate {
                    KBLinkedFromView(relPath: node.relativePath, service: service, onNavigate: onNavigate)
                }
            }
        }
        .background {
            Button("Find in Note") { find.show(inReader: showsReader) }
                .keyboardShortcut(AppShortcut.find)
                .disabled(isUnreadable)
                .frame(width: 0, height: 0)
                .opacity(0)
                .accessibilityHidden(true)
        }
        .background(Color.clear)
        .onChange(of: node.id) { _, _ in
            find.readerBarVisible = false   // a find bar belongs to the note it was opened on
            loadFile()
            readTrust()
        }
        .onAppear {
            loadFile()
            readTrust()
        }
        // Leaving the note finishes an edit still open: it is saved, as a
        // finished one is. There are no drafts to come back to.
        .onDisappear { save() }
        // So does covering it; the edit stays open for the way back.
        .onChange(of: isShown) { _, shown in if !shown { save() } }
        // Service reparses on FSEvents; re-check whether our open file moved
        // out from under us.
        .onReceive(service.objectWillChange) { _ in
            DispatchQueue.main.async { detectExternalChange() }
        }
        // Coming back to the app is when another editor's change shows up;
        // check then too, not only when the watcher's reparse lands.
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) { _ in
            detectExternalChange()
        }
        .onReceive(privacy?.$privatePaths.eraseToAnyPublisher()
                   ?? Empty<Set<String>, Never>().eraseToAnyPublisher()) { paths in
            isPrivate = paths.contains(node.relativePath)
        }
        .onReceive(changes?.$entries.eraseToAnyPublisher()
                   ?? Empty<[KBChangeEntry], Never>().eraseToAnyPublisher()) { entries in
            lastChange = KBTrustLine.latestChange(for: node.relativePath, in: entries)
        }
        .alert("File changed on disk", isPresented: $showConflict) {
            ForEach(ConflictChoice.allCases, id: \.self) { choice in
                Button(choice.title, role: choice.role) { resolveConflict(choice) }
            }
        } message: {
            Text("\(node.name) was modified by another process since you opened it. Overwrite it with your version, keep editing, or discard your changes and reload?")
        }
        .alert("Couldn't save", isPresented: Binding(
            get: { errorMessage != nil },
            set: { if !$0 { errorMessage = nil } }
        )) {
            Button("OK", role: .cancel) { errorMessage = nil }
        } message: {
            Text(errorMessage ?? "")
        }
        .alert("Couldn't open Obsidian", isPresented: $obsidianDidNotOpen) {
            Button("OK", role: .cancel) {}
        } message: {
            Text("Nothing on this Mac opened the note. Obsidian may not be installed.")
        }
        .alert("Discard your edits to \(node.displayName)?", isPresented: $showReloadConfirm) {
            ForEach(ReloadChoice.allCases, id: \.self) { choice in
                Button(choice.title, role: choice.role) {
                    if choice == .discardAndReload { loadFile() }
                }
            }
        } message: {
            Text("Reloading shows the file as it is on disk and throws away the changes you haven't saved.")
        }
    }

    // MARK: - Header

    /// The header: the note's path and name beside its controls when there's
    /// room for both, else the controls on a row of their own above the path.
    /// The path truncates in the middle and every control keeps its size, so
    /// a narrow reader never wraps a word a letter per line (UI audit T1).
    /// The trust line and the open comments sit under both.
    private var header: some View {
        let minTitleWidth = Self.minTitleWidth
        return VStack(alignment: .leading, spacing: 8) {
            ViewThatFits(in: .horizontal) {
                HStack(spacing: 12) {
                    titleColumn
                        .frame(minWidth: minTitleWidth, idealWidth: minTitleWidth,
                               maxWidth: .infinity, alignment: .leading)
                    controls(compact: false)
                }
                stacked(compact: false)
                // Narrower still: the buttons become icons.
                stacked(compact: true)
            }
            if isMarkdown { trust }
        }
        .padding(.horizontal, 20).padding(.vertical, 12)
    }

    private func stacked(compact: Bool) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            HStack(spacing: 8) {
                Spacer(minLength: 0)
                controls(compact: compact)
            }
            titleColumn.frame(maxWidth: .infinity, alignment: .leading)
        }
    }

    /// The narrowest the path and name get beside the controls before the
    /// controls move to their own row, at the Standard text size. At 160 pt
    /// the root crumb took half of it and the note's name was cut to about 8
    /// characters.
    nonisolated static let minTitleDesignWidth: CGFloat = 280

    /// The narrowest the folders crumb gets at the Standard text size: room
    /// for an ellipsis and a letter either side, never a clipped glyph.
    nonisolated static let minFolderCrumbDesignWidth: CGFloat = 32

    /// `minTitleDesignWidth` at a text-size `factor`. The crumbs and the
    /// name grow with Settings ▸ General ▸ Text size, so a fixed floor held
    /// fewer letters at every step up: at Largest the folders shrank to a
    /// bare "…" and the name to about 9 characters before the controls moved.
    nonisolated static func minTitleWidth(factor: CGFloat) -> CGFloat {
        DS.scaledSize(minTitleDesignWidth, factor: factor)
    }

    /// The gap between the breadcrumb's pieces (root, "/", folders, "/",
    /// name). `titleFloorScalesWithTextSize` subtracts it from the floor.
    nonisolated static let breadcrumbSpacing: CGFloat = 4

    nonisolated static func minFolderCrumbWidth(factor: CGFloat) -> CGFloat {
        DS.scaledSize(minFolderCrumbDesignWidth, factor: factor)
    }

    /// The floors at the user's text size. Read in `body`, so changing the
    /// setting re-lays out the header; a caller outside `body` gets the
    /// value once and doesn't follow later Text size changes.
    static var minTitleWidth: CGFloat { minTitleWidth(factor: TextScale.shared.factor) }
    static var minFolderCrumbWidth: CGFloat { minFolderCrumbWidth(factor: TextScale.shared.factor) }

    private var titleColumn: some View {
        VStack(alignment: .leading, spacing: 2) {
            breadcrumb
            HStack(spacing: 6) {
                Text(node.name).font(DS.font(.caption, .mono)).foregroundStyle(DS.Ink.p3)
                    .lineLimit(1).truncationMode(.middle)
                if isDirty {
                    // An in-place fix still open: it saves when finished.
                    Circle().fill(DS.Accent.fill).frame(width: 6, height: 6)
                    Text(isSaving ? "saving" : "editing").font(DS.font(.caption2)).foregroundStyle(DS.Accent.ink)
                        .lineLimit(1).fixedSize()
                }
            }
        }
    }

    /// The header's controls: Connections (the map on this note), Open in
    /// Obsidian (the way to edit a note), and Reveal in Finder. The page is
    /// for reading: no mode switch, Save, Rename or Delete.
    private func controls(compact: Bool) -> some View {
        HStack(spacing: 8) {
            if isMarkdown, let onConnections {
                Button { onConnections(node.relativePath) } label: {
                    if compact {
                        Label("Connections", systemImage: "point.3.connected.trianglepath.dotted").labelStyle(.iconOnly)
                    } else {
                        Label("Connections", systemImage: "point.3.connected.trianglepath.dotted")
                            .labelStyle(.titleAndIcon).lineLimit(1)
                    }
                }
                .buttonStyle(.dsSecondary)
                .fixedSize()
                .help("Show this note on the map with the notes linked to or from it")
                .accessibilityLabel("Connections")
            }

            if let obsidian = Self.obsidianURL(forRelativePath: node.relativePath) {
                Button {
                    if !NSWorkspace.shared.open(obsidian) { obsidianDidNotOpen = true }
                } label: {
                    // The narrowest header keeps the button, as its icon.
                    if compact {
                        Label("Open in Obsidian", systemImage: "arrow.up.forward.square").labelStyle(.iconOnly)
                    } else {
                        Label("Open in Obsidian", systemImage: "arrow.up.forward.square")
                            .labelStyle(.titleAndIcon).lineLimit(1)
                    }
                }
                .buttonStyle(.dsSecondary)
                .fixedSize()
                .help("Edit this note in Obsidian")
                .accessibilityLabel("Open in Obsidian")
            }

            Menu {
                Button("Reveal in Finder") { NSWorkspace.shared.activateFileViewerSelecting([node.url]) }
            } label: {
                // Named by its label's title, not `accessibilityLabel`: on
                // macOS 27 that modifier left the menu button reading the
                // symbol's own name ("More") as its label.
                Label("Note actions", systemImage: "ellipsis.circle").labelStyle(.iconOnly)
                    .font(DS.font(.headline)).foregroundStyle(DS.Ink.p3)
            }
            .menuStyle(.borderlessButton).frame(width: 28)
        }
        .fixedSize()
    }

    /// The crumbs after the root: the folders between, and the note's stem.
    /// Pure, so tests pin it.
    static func breadcrumbTail(_ relativePath: String) -> (folders: String, note: String) {
        let parts = relativePath.components(separatedBy: "/").dropFirst()
        guard let last = parts.last else { return ("", "") }
        let stem = (last as NSString).deletingPathExtension
        return (parts.dropLast().joined(separator: " / "), stem.isEmpty ? last : stem)
    }

    /// Root crumb (back to the overview), then the folders and the note on
    /// one line each truncating in the middle: the folders give way first,
    /// then the note's name.
    private var breadcrumb: some View {
        let root = node.relativePath.components(separatedBy: "/").first ?? ""
        let tail = Self.breadcrumbTail(node.relativePath)
        return HStack(spacing: Self.breadcrumbSpacing) {
            // Root crumb navigates back to the overview.
            Button(action: onOverview) {
                Text(root).lineLimit(1)
            }
            .buttonStyle(.ds(.link, size: .small))
            .fixedSize()
            .help("Back to what changed")
            if !tail.folders.isEmpty {
                Text("/").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4).fixedSize()
                KBCrumbFloorLayout(floor: Self.minFolderCrumbWidth) {
                    Text(tail.folders)
                        .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
                        .lineLimit(1).truncationMode(.middle)
                }
                .layoutPriority(0)
            }
            if !tail.note.isEmpty {
                Text("/").font(DS.font(.caption)).foregroundStyle(DS.Ink.p4).fixedSize()
                Text(tail.note)
                    .font(DS.font(.caption, weight: .semibold)).foregroundStyle(DS.Ink.p1)
                    .lineLimit(1).truncationMode(.middle)
                    .layoutPriority(1)
            }
        }
        .help(node.relativePath)
    }

    // MARK: - Trust line

    private var trustLine: KBTrustLine {
        KBTrustLine.make(isPrivate: isPrivate, lastVerified: KBTrustLine.lastVerified(in: draft),
                         lastChange: lastChange, now: Date())
    }

    /// The trust line, the Lab threads that use the note, then the comments to Scout still in it.
    @ViewBuilder
    private var trust: some View {
        let line = trustLine
        let comments = KBTrustLine.openComments(in: draft)
        let openThread = labUses.isEmpty ? nil : onOpenLabThread
        if !line.isEmpty || openThread != nil || !comments.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                if !line.isEmpty { Self.trustLineView(line) }
                if let openThread { Self.labUsesView(labUses, open: openThread) }
                if !comments.isEmpty { Self.commentsView(comments) }
            }
        }
    }

    /// Static so tests host what the page shows.
    static func trustLineView(_ line: KBTrustLine) -> some View {
        VStack(alignment: .leading, spacing: 2) {
            if line.isPrivate || line.verified != nil {
                HStack(spacing: 10) {
                    if line.isPrivate {
                        Label(KBTrustLine.privateWords, systemImage: "lock.fill")
                            .help("Private: only you and your own scheduled runs see this note")
                    }
                    if let verified = line.verified { Text(verified) }
                }
            }
            if let change = line.change {
                Text(change).lineLimit(2).truncationMode(.tail)
                    .fixedSize(horizontal: false, vertical: true)
            }
        }
        .font(DS.font(.caption)).foregroundStyle(DS.Ink.p3)
        .accessibilityElement(children: .combine)
    }

    /// "Used in the Lab:" and the threads that rest on the note.
    static func labUsesView(_ uses: [LabUse], open: @escaping (String) -> Void) -> some View {
        FlowLayout(spacing: 8, lineSpacing: 4) {
            Text(LabListCopy.usedInTheLab)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
            ForEach(uses, id: \.slug) { use in
                let title = PlainText.strippingInlineMarkdown(use.title)
                Button(title) { open(use.slug) }
                    .buttonStyle(.ds(.link, size: .small))
                    .accessibilityLabel("Open \(title)")
            }
        }
    }

    /// The comments to Scout still in the note: at most five, then a count.
    static func commentsView(_ comments: [KBTrustLine.Comment]) -> some View {
        VStack(alignment: .leading, spacing: 3) {
            Text(KBTrustLine.commentsHeading(comments.count))
                .font(DS.font(.caption, weight: .semibold)).foregroundStyle(DS.Accent.ink)
            ForEach(comments.prefix(5)) { c in
                Text(c.quote.map { "On \u{201C}\($0)\u{201D}: \(c.comment)" } ?? c.comment)
                    .font(DS.font(.caption)).foregroundStyle(DS.Ink.p2)
                    .lineLimit(2).fixedSize(horizontal: false, vertical: true)
            }
            if comments.count > 5 {
                Text("and \(comments.count - 5) more in the note").font(DS.font(.caption2)).foregroundStyle(DS.Ink.p4)
            }
        }
        .accessibilityElement(children: .combine)
    }

    /// Ask for the note's privacy label; take its last change from the
    /// "New and changed" list as last read. The note doesn't read that list
    /// itself: a read marks the list as seen, and here it isn't on screen.
    private func readTrust() {
        isPrivate = privacy?.privatePaths.contains(node.relativePath) ?? false
        lastChange = changes.flatMap { KBTrustLine.latestChange(for: node.relativePath, in: $0.entries) }
        guard isMarkdown, let privacy else { return }
        let note = node
        Task { await privacy.refresh([note]) }
    }

    // MARK: - Banners

    /// Shown the moment the file changes under an open edit, with both ways
    /// out; neither discards anything without asking.
    private var changedOnDiskBanner: some View {
        Self.changedOnDiskBanner(name: node.displayName, saveMine: { forceSave() },
                                 reload: { requestReload() })
    }

    /// Static so the layout tests host the banner the reader shows.
    static func changedOnDiskBanner(name: String, saveMine: @escaping @MainActor () -> Void,
                                    reload: @escaping @MainActor () -> Void) -> some View {
        DSBanner(tone: .warning, title: "\(name) changed on disk",
                 message: "Something else changed this file while you were editing it. Your edits are still here. "
                    + "Save your version to replace the file, or reload to see the new one.",
                 actions: [ProblemAction("Save My Version", perform: saveMine),
                           ProblemAction("Reload…", perform: reload)])
            .padding(.horizontal, 20).padding(.vertical, 8)
    }

    private var labPageHint: some View {
        Self.labPageHint(openLab: onOpenLab)
    }

    /// A Lab page's read-only hint: the Board's quiet read-only bar
    /// (`BoardView.readOnlyBar`), not a banner, since it's how the page
    /// always is rather than something that happened. Static so the layout
    /// tests host what the reader shows.
    static func labPageHint(openLab: (() -> Void)?) -> some View {
        HStack(spacing: 8) {
            Image(systemName: "eye")
                .foregroundStyle(DS.Ink.p4)
                .accessibilityHidden(true)
            Text(KBLabPages.notice)
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
            if let openLab {
                Button("Open the Lab", action: openLab)
                    .buttonStyle(.ds(.link, size: .small))
            }
            Spacer(minLength: 0)
        }
        .font(DS.font(.caption))
        .padding(.horizontal, 20).padding(.vertical, 8)
        .accessibilityElement(children: .contain)
    }

    // MARK: - Content

    private var unreadableState: some View {
        VStack(spacing: 12) {
            Spacer()
            Image(systemName: "exclamationmark.triangle")
                .font(DS.symbol(28)).foregroundStyle(DS.Status.warn)
            Text("Couldn't read \(node.name)")
                .dsFont(.title, .serif, weight: .medium).foregroundStyle(DS.Ink.p2)
            Text("It may not be UTF-8 text, or it may be unavailable right now. Scout won't change it until it can read it.")
                .font(DS.font(.label)).foregroundStyle(DS.Ink.p3)
                .multilineTextAlignment(.center).frame(maxWidth: 380)
            Button("Retry") { loadFile() }.buttonStyle(.dsPrimary)
            Spacer()
        }
        .frame(maxWidth: .infinity)
    }

    @ViewBuilder
    private var content: some View {
        if isUnreadable {
            unreadableState
        } else if !isMarkdown {
            KBSourceEditor(text: $draft, find: find, editable: false)
        } else {
            // Rendered, but fixable in place: double-click a paragraph,
            // heading, list item or table cell to fix just that piece.
            // Select any text to leave Scout a comment about it. A comment,
            // a finished fix and a ticked task each save at once.
            KBReaderWebView(source: $draft, resolve: { [service] in service.resolveWikilink($0) },
                            onRequestSave: { save() }, onEditFinished: { save() },
                            find: find, editable: access.canEdit)
        }
    }

    // MARK: - Actions

    /// A Reload button: reloads at once with nothing to lose, else asks.
    private func requestReload() {
        Self.requestReload(isDirty: isDirty, reload: { loadFile() }, askToDiscard: { showReloadConfirm = true })
    }

    /// Load from disk. A Reload button reaches it through `requestReload()`,
    /// which asks first when an edit is open.
    private func loadFile() {
        apply(Self.resolveLoad(
            diskText: service.readFile(node.url),
            fileExists: FileManager.default.fileExists(atPath: node.url.path),
            diskDate: GuardedFileWrite.fsModificationDate(node.url)))
    }

    private func apply(_ result: LoadResult) {
        externallyChanged = false
        switch result {
        case .unreadable:
            isUnreadable = true
            draft = ""
            originalText = ""
            baselineContents = nil
            baselineDate = GuardedFileWrite.fsModificationDate(node.url)
        case .loaded(let text, let date):
            isUnreadable = false
            draft = text ?? ""
            originalText = text ?? ""
            baselineContents = text
            baselineDate = date
        }
    }

    private func resolveConflict(_ choice: ConflictChoice) {
        switch choice {
        case .overwrite: forceSave()
        // Edits stay; the banner keeps the conflict visible until resolved.
        case .keepEditing: externallyChanged = true
        case .reload: loadFile()
        }
    }

    /// Detect an external change to the open file: the mtime is the cheap
    /// trigger, a content compare confirms (so the app's own atomic save or a
    /// same-content touch doesn't flag). Silently reloads if no edit is
    /// open; otherwise flags the banner.
    private func detectExternalChange() {
        guard !isSaving else { return }
        // Can't recover from unreadable by comparing contents: just retry.
        if isUnreadable {
            if service.readFile(node.url) != nil { loadFile() }
            return
        }
        guard FileManager.default.fileExists(atPath: node.url.path) else { return }
        let url = node.url
        switch Self.externalChange(isDirty: isDirty, baselineDate: baselineDate,
                                   currentDate: GuardedFileWrite.fsModificationDate(url),
                                   baselineContents: baselineContents,
                                   diskText: { service.readFile(url) }) {
        case .none: break
        case .sameContent(let date): baselineDate = date
        case .reload: loadFile()
        case .conflict: externallyChanged = true
        }
    }

    /// What a change on disk means for the open note: the mtime is the cheap
    /// trigger, the content compare confirms (the app's own atomic save or a
    /// same-content touch isn't a change). Pure, so tests pin it.
    enum ExternalChange: Equatable {
        case none
        /// The mtime moved but the text didn't: track the new mtime.
        case sameContent(Date)
        /// Changed, nothing unsaved: show the new text.
        case reload
        /// Changed under an open edit: say so at once.
        case conflict
    }

    static func externalChange(isDirty: Bool, baselineDate: Date?, currentDate: Date?,
                               baselineContents: String?, diskText: () -> String?) -> ExternalChange {
        guard let currentDate, currentDate != baselineDate else { return .none }
        guard diskText() != baselineContents else { return .sameContent(currentDate) }
        return isDirty ? .conflict : .reload
    }

    private func save() {
        guard access.canEdit, !isUnreadable else { return }
        // One save at a time; what was finished meanwhile is saved after it. Asked before
        // `isDirty`: text put back as it was differs from what is being written, not from
        // `originalText`.
        guard !isSaving else { saveWanted = true; return }
        guard isDirty else { return }
        performSave(baseline: baselineContents)
    }

    /// Overwrite despite a detected conflict — re-baseline to what's on disk
    /// right now so the guard passes, then save.
    private func forceSave() {
        // A second click mid-save would re-baseline against the file this
        // save is writing and report a false change on disk.
        guard access.canEdit, !isSaving else { return }
        performSave(baseline: service.readFile(node.url))
    }

    private func performSave(baseline captured: String?) {
        isSaving = true
        let contents = draft
        Task {
            do {
                let change = try await writer.save(fileURL: node.url, contents: contents,
                                                   baselineContents: captured, label: node.displayName)
                await MainActor.run {
                    markSaved(contents)
                    registerUndo(change)
                    saveIfWanted()
                }
            } catch KBWriterError.conflict {
                await MainActor.run { isSaving = false; saveWanted = false; showConflict = true }
            } catch {
                await MainActor.run {
                    // A commit failure means the file itself was written —
                    // reflect the saved state, then surface the git problem.
                    errorMessage = WriteProblem.from(error, action: "change the note").message
                    if case KBWriterError.commitFailed = error {
                        markSaved(contents)
                        saveIfWanted()
                    } else {
                        isSaving = false
                        saveWanted = false
                    }
                }
            }
        }
    }

    /// Runs the save asked for while the last one was being written.
    private func saveIfWanted() {
        guard saveWanted else { return }
        saveWanted = false
        save()
    }

    private func registerUndo(_ change: VaultChange?) {
        guard let change else { return }
        let writer = writer
        vaultUndo.register(
            .restoring(change) { change, direction in try await writer.restore(change, direction) },
            with: undoManager
        ) { [service] in service.reload() }
    }

    private func markSaved(_ contents: String) {
        originalText = contents
        baselineContents = contents
        baselineDate = GuardedFileWrite.fsModificationDate(node.url)
        externallyChanged = false
        isSaving = false
    }
}

/// Plain-text view of a file that isn't a note (the `.yaml` files), with a
/// monospaced font over the recessed paper surface, read the way the plugin
/// writes it. A text view of its own rather than `TextEditor`, which has no
/// find bar on macOS: ⌘F here opens the system one (UI audit #77).
struct KBSourceEditor: NSViewRepresentable {
    @Binding var text: String
    var find: KBFindController? = nil
    /// False shows the text read-only: selectable and findable, never
    /// typed into.
    var editable: Bool = true

    func makeCoordinator() -> Coordinator { Coordinator(text: $text) }

    func makeNSView(context: Context) -> NSScrollView {
        let scroll = NSTextView.scrollableTextView()
        scroll.borderType = .noBorder
        scroll.drawsBackground = true
        scroll.backgroundColor = NSColor(DS.Paper.sunk)
        guard let tv = scroll.documentView as? NSTextView else { return scroll }
        tv.delegate = context.coordinator
        tv.isRichText = false
        tv.isEditable = editable
        tv.allowsUndo = true
        tv.usesFindBar = true
        tv.isIncrementalSearchingEnabled = true
        tv.isAutomaticQuoteSubstitutionEnabled = false
        tv.isAutomaticDashSubstitutionEnabled = false
        tv.isAutomaticTextReplacementEnabled = false
        tv.isAutomaticSpellingCorrectionEnabled = false
        tv.textContainerInset = NSSize(width: 12, height: 10)
        tv.backgroundColor = NSColor(DS.Paper.sunk)
        tv.drawsBackground = true
        tv.string = text
        context.coordinator.applyStyle(to: tv)
        find?.textView = tv
        return scroll
    }

    func updateNSView(_ scroll: NSScrollView, context: Context) {
        context.coordinator.text = $text
        guard let tv = scroll.documentView as? NSTextView else { return }
        find?.textView = tv
        // Covered by another page in the Lab, it has no keys and Tab passes it by.
        let enabled = context.environment.isEnabled
        if !enabled { tv.window?.releaseKeys(from: tv) }
        if tv.isEditable != (editable && enabled) { tv.isEditable = editable && enabled }
        if tv.isSelectable != enabled { tv.isSelectable = enabled }
        context.coordinator.applyStyle(to: tv)
        if tv.string != text {
            let sel = tv.selectedRange()
            // Typing undo recorded against the old text would replay onto the
            // new one (a reload, or a reverted save).
            context.coordinator.textUndo.removeAllActions()
            tv.string = text
            let len = (text as NSString).length
            tv.setSelectedRange(NSRange(location: min(sel.location, len), length: 0))
        }
    }

    final class Coordinator: NSObject, NSTextViewDelegate {
        var text: Binding<String>
        /// The editor's own typing undo, kept apart from the window's, which
        /// holds the vault's undo steps (saves).
        let textUndo = UndoManager()
        /// The font and colour last applied. Compared with these, not with
        /// `tv.font`: a note starting with an emoji or CJK reports AppKit's
        /// fallback font there, which would restyle the note on every key.
        private var appliedFont: NSFont?
        private var appliedInk: NSColor?
        init(text: Binding<String>) { self.text = text }

        /// Font and colour, applied on every update too so Settings ▸ General
        /// ▸ Text size reaches an open note without reopening it.
        func applyStyle(to tv: NSTextView) {
            let font = Self.mono(12.5)
            if font != appliedFont { tv.font = font; appliedFont = font }
            let ink = NSColor(DS.Ink.p1)
            if ink != appliedInk { tv.textColor = ink; appliedInk = ink }
        }

        /// The bundled monospaced brand face, else the system's.
        static func mono(_ size: CGFloat) -> NSFont {
            let size = DS.scaled(size)
            if DS.BrandFont.available, let font = NSFont(name: DS.BrandFont.jetBrainsMono(.regular), size: size) { return font }
            return NSFont.monospacedSystemFont(ofSize: size, weight: .regular)
        }

        func undoManager(for view: NSTextView) -> UndoManager? { textUndo }

        func textDidChange(_ notification: Notification) {
            guard let tv = notification.object as? NSTextView else { return }
            text.wrappedValue = tv.string
        }
    }
}

/// The note column's layout: its child at the size offered, and never a
/// height taller than the one offered. A banner's text wraps at whatever
/// width it gets, and the split view measures the detail column's minimum
/// size in its own hosting view at a near-zero width (the window's 1070 pt
/// minimum frame doesn't reach it). There the "changed on disk" banner
/// asked for about 2,300 pt, and the split view centred that overflow,
/// pushing the window's content up by half of it. Width passes through
/// unchanged, so the page's minimum width doesn't move.
struct KBNoteColumnLayout: Layout {
    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let child = subviews.first else { return .zero }
        let size = child.sizeThatFits(proposal)
        guard let offered = proposal.height else { return size }
        return CGSize(width: size.width, height: min(size.height, offered))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for child in subviews {
            child.place(at: bounds.origin, anchor: .topLeading, proposal: ProposedViewSize(bounds.size))
        }
    }
}

/// A crumb that never gets narrower than `floor` (or its own width, when
/// that's less), so a squeezed folder path truncates to "p…s" instead of a
/// clipped glyph, and a short one gets no padding.
struct KBCrumbFloorLayout: Layout {
    let floor: CGFloat

    func sizeThatFits(proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) -> CGSize {
        guard let child = subviews.first else { return .zero }
        return child.sizeThatFits(widened(proposal, child))
    }

    func placeSubviews(in bounds: CGRect, proposal: ProposedViewSize, subviews: Subviews, cache: inout ()) {
        for child in subviews {
            child.place(at: CGPoint(x: bounds.minX, y: bounds.midY), anchor: .leading,
                        proposal: ProposedViewSize(bounds.size))
        }
    }

    private func widened(_ proposal: ProposedViewSize, _ child: LayoutSubview) -> ProposedViewSize {
        guard let width = proposal.width else { return proposal }
        let natural = child.sizeThatFits(.unspecified).width
        return ProposedViewSize(width: max(width, min(floor, natural)), height: proposal.height)
    }
}
