import AppKit
import SwiftUI

/// A note opened from the Daily Briefing (a linked note, a note reference or a digest row), read only, on the
/// Daily Briefing's page stack: the prototype's `openMeeting` for a note. A header with the note's name, kind
/// and updated day; a main column with its path and the rendered note; a side column with Details and the ways
/// out to the Knowledge Base and Obsidian.
///
/// The note is read directly from disk, even before the Knowledge Base index is ready. Index entries
/// enrich its facts and offer navigation to the Knowledge Base; unindexed notes use their disk dates.
///
/// A link inside the note opens on the stack: the next note, or the page of an action item whose context note
/// it names (`BriefingLinkRoute`). Esc goes back one level, from the page or from inside the rendered note
/// (`KBReaderWebView.onEscape`).
struct BriefingNotePage: View {
    /// The wikilink target, as linked ("people/priya").
    let target: String
    let scoutDirectory: URL
    let crumbs: [BriefingBreadcrumb.Crumb]
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    /// Opens a link over this page, through `BriefingLinkRoute`; every link inside the note goes through it.
    let openNote: (String) -> Void
    /// Opens the note on the Knowledge Base page, by its vault-relative path.
    let openInKnowledgeBase: (String) -> Void
    /// Back on an Esc the rendered note passed on (through its bridge, a moment after the key). Nil: `onBack`.
    var onReaderEscape: (() -> Void)?
    /// Off only in tests that hold the index in its first state.
    var loadsIndex = true

    @EnvironmentObject var knowledgeBase: KnowledgeBaseService
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    /// The last safe disk read, keyed by target, resolved path and index generation.
    @State private var read: (key: ReadKey, path: String?, outcome: BriefingNoteFile.Outcome)?
    /// The note's kind and updated day from the index, worked out with each read, not on every body pass;
    /// both at once, so the header's meta appears in one piece.
    @State private var indexed: Indexed?
    /// The height the note's box has to fill (`mainColumn`).
    @State private var noteRoom: CGFloat = 0
    @FocusState private var pageFocused: Bool
    /// Tab brought the keys to the page: only then does its header show the ring (`BriefingPageRing`).
    @State private var keysByTab = false

    /// The note box never gets shorter than this: in a short window the main column scrolls instead.
    static let minNoteHeight: CGFloat = 200

    private var outcome: BriefingNoteFile.Outcome? {
        guard let read, read.key.path == readKey.path, read.key.target == target,
              read.key.directory == scoutDirectory else { return nil }
        return read.outcome
    }

    private struct ReadKey: Equatable, Sendable {
        let target: String
        let path: String
        let directory: URL
        let generation: Int
    }

    private struct Indexed {
        let path: String
        let kind: String?
        /// "December 8, 2026".
        let updated: String?
    }

    var body: some View {
        BriefingPageFrame(crumbs: crumbs, pager: nil, onBack: onBack, onCrumb: onCrumb, onPage: { _ in },
                          scrollsContent: false) {
            header
        } content: {
            content
        } bar: {
            EmptyView()
        }
        .preference(key: AskContextPreference.self,
                    value: openPath.map { .note(title: BriefingBreadcrumb.noteName(target), path: $0) })
        .readOnlyPageKeys($pageFocused, byTab: $keysByTab, onBack: onBack)
        .onAppear { if loadsIndex { knowledgeBase.load() } }
        .task(id: readKey) {
            let key = readKey
            let work = Task.detached(priority: .userInitiated) { () -> (path: String?, outcome: BriefingNoteFile.Outcome) in
                // Validate the original spelling too, before accepting an index-supplied path.
                guard BriefingNoteFile.markdownPath(key.target) != nil else {
                    return (nil, .refused)
                }
                return BriefingNoteFile.readWithPath(target: key.path, scoutDirectory: key.directory)
            }
            let result = await withTaskCancellationHandler { await work.value } onCancel: { work.cancel() }
            guard !Task.isCancelled else { return }
            indexed = nil
            if let path = result.path, result.outcome != .refused,
               knowledgeBase.index.textByFile[path] != nil {
                let diskUpdated: String?
                if case .found(let file) = result.outcome {
                    diskUpdated = PageDates.long(file.modified, calendar: calendar, locale: locale)
                } else {
                    diskUpdated = nil
                }
                indexed = Indexed(path: path, kind: knowledgeBase.index.typeByFile[path],
                                  updated: updatedDay(path) ?? diskUpdated)
            }
            read = (key, result.path, result.outcome)
        }
        // A link in the note opens on the stack here, never on the Knowledge Base page.
        .environment(\.openKBNote, StableAction(owner: "note page") { openNote($0) })
    }

    /// Cached text can recover a safe existing file's read failure, never a refused path.
    private var noteText: String? {
        switch outcome {
        case .found(let file): return file.text
        case .unreadable:
            return openPath.flatMap { knowledgeBase.index.textByFile[$0] }
        default: return nil
        }
    }

    private var waitsForIndex: Bool {
        guard knowledgeBase.state == .idle || knowledgeBase.state == .loading else { return false }
        switch outcome {
        case nil, .missing, .unreadable: return noteText == nil
        case .found, .refused: return false
        }
    }

    private var openPath: String? {
        guard outcome != nil else { return nil }
        return read?.path
    }

    private var readKey: ReadKey {
        let safeTarget = BriefingNoteFile.markdownPath(target)
        let path = safeTarget.flatMap { knowledgeBase.resolveWikilink($0) } ?? target
        return ReadKey(target: target, path: path, directory: scoutDirectory,
                       generation: knowledgeBase.indexGeneration)
    }

    // MARK: - Header (the prototype's `.mh`)

    /// The heading's accessibility identifier for `target`.
    nonisolated static func headingIdentifier(_ target: String) -> String { "note-page " + target }

    private var header: some View {
        BriefingPageHeader(dot: DS.Ink.p3, ringed: pageFocused && keysByTab) {
            Text(BriefingBreadcrumb.noteName(target))
                .foregroundStyle(DS.Ink.p1)
                // Which target the page was opened on: for tests, never read aloud.
                .accessibilityIdentifier(Self.headingIdentifier(target))
        } meta: {
            if let path = openPath {
                meta(path)
            }
        }
    }

    /// Index facts when available; an unindexed note has only its disk modification day.
    @ViewBuilder
    private func meta(_ path: String) -> some View {
        if let indexed, indexed.path == path {
            HStack(spacing: 8) {
                if let kind = indexed.kind {
                    Text("\(kind) note").dsTag(.mono)
                }
                if let updated = indexed.updated {
                    Text("updated \(updated)").dsTag(.mono)
                }
            }
        } else if case .found(let file) = outcome {
            Text("updated \(PageDates.long(file.modified, calendar: calendar, locale: locale))").dsTag(.mono)
        }
    }

    private func updatedDay(_ path: String) -> String? {
        guard let text = knowledgeBase.index.textByFile[path],
              let updated = NoteFrontmatter(text: text, timeZone: calendar.timeZone).updated else { return nil }
        return PageDates.long(updated, calendar: calendar, locale: locale)
    }

    // MARK: - Content

    @ViewBuilder
    private var content: some View {
        if outcome == nil || waitsForIndex {
            ProgressView()
                .controlSize(.small)
                .accessibilityLabel("Reading the note")
                .padding(.horizontal, 40)
                .padding(.top, 28)
        } else if let path = openPath, noteText != nil {
            grid(path)
        } else {
            switch outcome {
            case .missing:
                fallback("This note was not found.")
            case .unreadable:
                fallback("This note could not be read.")
            case .refused:
                fallback("This note cannot be opened.")
            case nil, .found:
                EmptyView()
            }
        }
    }

    private func fallback(_ message: String) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            Text(message)
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p2)
            if let path = openPath, let url = KBEditorView.obsidianURL(forRelativePath: path) {
                Button("Open in Obsidian") { NSWorkspace.shared.open(url) }
                    .buttonStyle(.ds(.secondary, size: .small))
            }
        }
        .padding(.horizontal, 40)
        .padding(.top, 28)
    }

    // MARK: - The two columns (the prototype's `.dgrid`)

    /// The rendered note scrolls inside its own box, which fills the main column; the side column stays put.
    private func grid(_ path: String) -> some View {
        BriefingPageColumns(mainScrolls: false) { mainColumn(path) } side: { sideColumn(path) }
    }

    /// The prototype's `.kbfile` line, then the note in its `.kbdoc` box, which fills the rest of the column
    /// and scrolls inside itself. Under `minNoteHeight` of room the box keeps that height and the column
    /// scrolls instead, so the page still fits a short window.
    private func mainColumn(_ path: String) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(path)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
            ThinScrollView {
                noteBox(path)
                    .frame(height: max(noteRoom, Self.minNoteHeight), alignment: .top)
            }
            .scrollBounceBehavior(.basedOnSize)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .onGeometryChange(for: CGFloat.self) { $0.size.height } action: { noteRoom = $0 }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
    }

    @ViewBuilder
    private func noteBox(_ path: String) -> some View {
        if let text = noteText {
            // A `#tag` click in the note does nothing here: no tag handler is set outside the Knowledge Base.
            KBReaderWebView(source: .constant(text), resolve: { knowledgeBase.resolveWikilink($0) },
                            editable: false, onEscape: onReaderEscape ?? onBack)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .clipShape(RoundedRectangle(cornerRadius: 12))
                .editorialCard(padding: 0, cornerRadius: 12)
        }
    }

    // MARK: - Side column (the prototype's `.drail`)

    private func sideColumn(_ path: String) -> some View {
        let facts = facts(path)
        return VStack(alignment: .leading, spacing: 14) {
            if !facts.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    PageSectionLabel("Details")
                    PageFactList(facts: facts)
                }
            }
            VStack(alignment: .leading, spacing: 6) {
                if indexed?.path == path {
                    PageLinkRow(title: "Open in Knowledge Base", systemImage: "doc.text",
                                sublabel: "with the file tree, links and graph", opens: .inApp, help: path) {
                        openInKnowledgeBase(path)
                    }
                }
                if let url = KBEditorView.obsidianURL(forRelativePath: path) {
                    PageLinkRow(title: "Open in Obsidian", systemImage: "arrow.up.forward.app",
                                opens: .outside, help: url.absoluteString) {
                        NSWorkspace.shared.open(url)
                    }
                }
            }
        }
    }

    /// Kind (the frontmatter's `type:`) and Updated, when the note has them.
    private func facts(_ path: String) -> [ActionItemPage.Fact] {
        var facts: [ActionItemPage.Fact] = []
        guard let indexed, indexed.path == path else {
            if case .found(let file) = outcome {
                facts.append(.init(label: "Updated", value: PageDates.long(file.modified, calendar: calendar, locale: locale)))
            }
            return facts
        }
        if let kind = indexed.kind {
            facts.append(.init(label: "Kind", value: kind.prefix(1).uppercased() + kind.dropFirst()))
        }
        if let updated = indexed.updated {
            facts.append(.init(label: "Updated", value: updated))
        }
        return facts
    }
}
