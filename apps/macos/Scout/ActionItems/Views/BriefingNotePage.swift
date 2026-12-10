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
/// A link inside the note opens the next note on the stack. Esc goes back one level.
struct BriefingNotePage: View {
    /// The wikilink target, as linked ("people/priya"); for a prep page, its note.
    let target: String
    let scoutDirectory: URL
    let crumbs: [BriefingBreadcrumb.Crumb]
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    /// Opens a page over this one; every link inside the note goes through it.
    let push: (BriefingRoute) -> Void
    /// Opens the note on the Knowledge Base page, by its vault-relative path.
    let openInKnowledgeBase: (String) -> Void
    /// Off only in tests that hold the index in its first state.
    var loadsIndex = true

    @EnvironmentObject var knowledgeBase: KnowledgeBaseService
    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale

    /// The note's text as last read, and the path it was read from.
    @State private var read: (path: String, text: String)?
    @FocusState private var pageFocused: Bool

    private var outcome: KBNoteRequest.Outcome {
        KBNoteRequest.outcome(target: target, state: knowledgeBase.state) { knowledgeBase.resolveWikilink($0) }
    }

    /// What to read, and when to read it again: the path, and the index's copy of the note, which the
    /// Knowledge Base's watcher keeps current.
    private struct ReadKey: Equatable {
        let path: String
        let indexed: String?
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
        .dsFocusContainer($pageFocused, showsCursor: pageFocused)
        .onKeyPress(phases: .down) { press in
            // The action item page's rule with nothing to write: only Esc, and only while the page has the keys.
            guard ActionItemPageKeys.action(for: press.key, modifiers: press.modifiers, done: false,
                                            writable: false, ownsKeys: pageFocused) == .back else { return .ignored }
            onBack()
            return .handled
        }
        .pageTakesKeysBackOnClick { BriefingPageKeys.reclaim($pageFocused) }
        .onAppear {
            if loadsIndex { knowledgeBase.load() }
            // A turn later: until then the page's focus sink isn't in its window, and the focus would be dropped.
            DispatchQueue.main.async { pageFocused = true }
        }
        .task(id: openPath.map { ReadKey(path: $0, indexed: knowledgeBase.index.textByFile[$0]) }) {
            guard let path = openPath else { read = nil; return }
            let text = knowledgeBase.readFile(scoutDirectory.appendingPathComponent(path))
            read = text.map { (path, $0) }
        }
        // A link in the note opens the next note here, never on the Knowledge Base page.
        .environment(\.openKBNote, StableAction(owner: "note page") { push(.note($0)) })
    }

    private var openPath: String? {
        if case .open(let path) = outcome { return path } else { return nil }
    }

    /// The text read for `path`, once it has been read.
    private func text(for path: String) -> String? {
        guard let read, read.path == path else { return nil }
        return read.text
    }

    // MARK: - Header (the prototype's `.mh`)

    private var header: some View {
        BriefingPageHeader(dot: DS.Ink.p3, ringed: pageFocused) {
            Text(BriefingBreadcrumb.noteName(target))
                .foregroundStyle(DS.Ink.p1)
        } meta: {
            if let path = openPath {
                meta(path)
            }
        }
    }

    /// "person note", "updated December 8, 2026": what the index and the frontmatter say.
    private func meta(_ path: String) -> some View {
        let updated = updatedDay(path)
        return HStack(spacing: 8) {
            if let kind = knowledgeBase.index.typeByFile[path] {
                Text("\(kind) note").dsTag(.mono)
            }
            if let updated {
                Text("updated \(updated)").dsTag(.mono)
            }
        }
    }

    private func updatedDay(_ path: String) -> String? {
        guard let text = text(for: path),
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
            grid(path)
        }
    }

    /// "This note is not in the knowledge base." and a way to open it in Obsidian.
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

    /// The prototype's `.kbfile` line, then the note in its `.kbdoc` box.
    private func mainColumn(_ path: String) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            Text(path)
                .font(DS.font(.caption))
                .foregroundStyle(DS.Ink.p3)
                .lineLimit(1)
                .truncationMode(.middle)
                .textSelection(.enabled)
            if let text = text(for: path) {
                KBReaderWebView(source: .constant(text), resolve: { knowledgeBase.resolveWikilink($0) },
                                editable: false)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
                    .clipShape(RoundedRectangle(cornerRadius: 12))
                    .editorialCard(padding: 0, cornerRadius: 12)
            }
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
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
        if let kind = knowledgeBase.index.typeByFile[path] {
            facts.append(.init(label: "Kind", value: kind.prefix(1).uppercased() + kind.dropFirst()))
        }
        if let updated = updatedDay(path) {
            facts.append(.init(label: "Updated", value: updated))
        }
        return facts
    }
}
