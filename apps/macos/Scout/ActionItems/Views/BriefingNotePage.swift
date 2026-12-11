import AppKit
import SwiftUI

/// A note opened from the Daily Briefing (a linked note, a note reference, a digest row or a meeting's prep
/// note), read only, on the Daily Briefing's page stack: the prototype's `openMeeting` for a note. A header
/// with the note's name, kind and updated day; a main column with its path and the rendered note; a side
/// column with Details and the ways out to the Knowledge Base and Obsidian.
///
/// The note is found through the Knowledge Base's index, which the page asks for on appear
/// (`KnowledgeBaseService.load()`, a no-op once it is loaded and watched). Until the index is built the page
/// waits; a note the index does not know, or a vault without a knowledge base, offers Obsidian instead.
///
/// A link inside the note opens on the stack: the next note, or the page of an action item whose context note
/// it names (`BriefingLinkRoute`). Esc goes back one level, from the page or from inside the rendered note
/// (`KBReaderWebView.onEscape`).
struct BriefingNotePage: View {
    /// The wikilink target, as linked ("people/priya"); for a meeting, its file's target.
    let target: String
    /// The header's title: a meeting's name, as its crumb names it. Nil: the note's name.
    var title: String? = nil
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

    /// The last read: what it was for, and the file's text (nil: the read failed).
    @State private var read: (key: ReadKey, text: String?)?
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

    private var outcome: KBNoteRequest.Outcome {
        KBNoteRequest.outcome(target: target, state: knowledgeBase.state) { knowledgeBase.resolveWikilink($0) }
    }

    /// What to read, and when to read it again: the path, and the index's generation, which moves on every
    /// scan the Knowledge Base's watcher runs (cheap to compare, unlike the note's text).
    private struct ReadKey: Equatable {
        let path: String
        let generation: Int
    }

    private struct Indexed {
        let path: String
        let kind: String?
        /// "December 8, 2026".
        let updated: String?
    }

    /// The note's text for the page: the file as read, else the index's copy of it.
    private enum NoteText {
        /// The read has not landed yet.
        case pending
        case text(String)
        /// Neither the file nor the index has it (unreadable, not UTF-8).
        case unreadable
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
        .readOnlyPageKeys($pageFocused, byTab: $keysByTab, onBack: onBack)
        .onAppear { if loadsIndex { knowledgeBase.load() } }
        .task(id: readKey) {
            guard let key = readKey else { read = nil; indexed = nil; return }
            indexed = Indexed(path: key.path, kind: knowledgeBase.index.typeByFile[key.path],
                              updated: updatedDay(key.path))
            read = (key, knowledgeBase.readFile(scoutDirectory.appendingPathComponent(key.path)))
        }
        // A link in the note opens on the stack here, never on the Knowledge Base page.
        .environment(\.openKBNote, StableAction(owner: "note page") { openNote($0) })
    }

    private var openPath: String? {
        if case .open(let path) = outcome { return path } else { return nil }
    }

    private var readKey: ReadKey? {
        openPath.map { ReadKey(path: $0, generation: knowledgeBase.indexGeneration) }
    }

    /// The text for `path`. A read for an older generation still counts, so a rescan does not flash the
    /// spinner; a failed read falls back to the index's copy.
    private func noteText(_ path: String) -> NoteText {
        guard let read, read.key.path == path else { return .pending }
        if let text = read.text ?? knowledgeBase.index.textByFile[path] { return .text(text) }
        return .unreadable
    }

    // MARK: - Header (the prototype's `.mh`)

    /// The heading's accessibility identifier for `target`.
    nonisolated static func headingIdentifier(_ target: String) -> String { "note-page " + target }

    private var header: some View {
        BriefingPageHeader(dot: DS.Ink.p3, ringed: pageFocused && keysByTab) {
            Text(title ?? BriefingBreadcrumb.noteName(target))
                .foregroundStyle(DS.Ink.p1)
                // Which target the page was opened on (a meeting's is its file's path): for tests, never read aloud.
                .accessibilityIdentifier(Self.headingIdentifier(target))
        } meta: {
            if let path = openPath {
                meta(path)
            }
        }
    }

    /// "person note", "updated December 8, 2026": both from the index, so they appear together.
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
        switch outcome {
        case .wait:
            ProgressView()
                .controlSize(.small)
                .accessibilityLabel("Loading the knowledge base")
                .padding(.horizontal, 40)
                .padding(.top, 28)
        case .fallback:
            fallback
        case .open(let path):
            if case .unreadable = noteText(path) {
                fallback
            } else {
                grid(path)
            }
        }
    }

    /// "This note is not in the knowledge base." and a way to open it in Obsidian. Also for a note the
    /// index lists but nobody can read: the page has nothing to show either way.
    private var fallback: some View {
        VStack(alignment: .leading, spacing: 14) {
            Text("This note is not in the knowledge base.")
                .dsFont(.headline, .serif)
                .foregroundStyle(DS.Ink.p2)
            if let url = KBNoteRequest.fallbackURL(for: target) {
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
            ScrollView {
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
        switch noteText(path) {
        case .text(let text):
            // A `#tag` click in the note does nothing here: no tag handler is set outside the Knowledge Base.
            KBReaderWebView(source: .constant(text), resolve: { knowledgeBase.resolveWikilink($0) },
                            editable: false, onEscape: onReaderEscape ?? onBack)
                .frame(maxWidth: .infinity, maxHeight: .infinity)
                .clipShape(RoundedRectangle(cornerRadius: 12))
                .editorialCard(padding: 0, cornerRadius: 12)
        case .pending, .unreadable:
            ProgressView()
                .controlSize(.small)
                .accessibilityLabel("Reading the note")
                .frame(maxWidth: .infinity, alignment: .leading)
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
                PageLinkRow(title: "Open in Knowledge Base", systemImage: "doc.text",
                            sublabel: "with the file tree, links and graph", opens: .inApp, help: path) {
                    openInKnowledgeBase(path)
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
        guard let indexed, indexed.path == path else { return facts }
        if let kind = indexed.kind {
            facts.append(.init(label: "Kind", value: kind.prefix(1).uppercased() + kind.dropFirst()))
        }
        if let updated = indexed.updated {
            facts.append(.init(label: "Updated", value: updated))
        }
        return facts
    }
}
