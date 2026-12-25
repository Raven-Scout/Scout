import AppKit
import SwiftUI
import WebKit

/// The Lab's right side: the chosen thread or the findings page (`base`), and the notes and
/// threads opened over it from links.
///
/// Every open page stays mounted under the one on top, so going back finds its scroll
/// position and anything half typed as they were left. A covered page is invisible, takes no
/// clicks or shortcuts, and VoiceOver skips it.
struct LabReadingPane<Base: View>: View {
    @ObservedObject var reader: LabReader
    let privacy: KBPrivacyLabelService?
    /// The page under the open ones; the Bool says whether it is the one showing.
    @ViewBuilder let base: (Bool) -> Base

    @EnvironmentObject private var lab: LabService
    @EnvironmentObject private var appState: AppState
    @EnvironmentObject private var knowledgeBase: KnowledgeBaseService
    @EnvironmentObject private var writerBox: KnowledgeBaseWriterBox

    var body: some View {
        ZStack(alignment: .topLeading) {
            base(reader.stack.pages.isEmpty)
                .modifier(LabPageLayer(isShown: reader.stack.pages.isEmpty))
            ForEach(reader.stack.pages, id: \.self) { page in
                let isShown = page == reader.stack.top
                VStack(alignment: .leading, spacing: 0) {
                    bar(page)
                    EditorialRule()
                    content(page, isShown: isShown)
                        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
                }
                .modifier(LabPageLayer(isShown: isShown))
            }
        }
        .overlay(alignment: .bottom) {
            if let click = reader.missedClick {
                LabMissedLinkMessage(name: click.name)
                    .task(id: click) {
                        ListCursorAnnouncement.post(LabListCopy.noteNotFound(click.name))
                        try? await Task.sleep(for: .seconds(LabMissedLinkMessage.seconds))
                        if !Task.isCancelled { reader.clearMissed(click) }
                    }
            }
        }
        // A rescan may have found an open note's label changed. The Knowledge Base's tree asks
        // again (`KBBadgedTreeView`); the Lab has no tree, so the pane does.
        .onReceive(knowledgeBase.$tree) { tree in
            guard let privacy else { return }
            let notes = reader.stack.pages.compactMap { page -> KBNode? in
                guard case .note(let path) = page else { return nil }
                return KnowledgeBaseView.findNode(path: path, in: tree)
            }
            if !notes.isEmpty { Task { await privacy.refresh(notes) } }
        }
        // A note whose link was clicked has the keys, and would keep them once covered.
        .onChange(of: reader.stack.top) { _, _ in
            if let window = NSApp.keyWindow, window.firstResponder is WKWebView { window.makeFirstResponder(nil) }
        }
    }

    // MARK: - Bar

    /// `‹ Back`, then where the page sits (`<thread> › <page>`), then Open in Knowledge Base.
    private func bar(_ page: LabReadingPage) -> some View {
        HStack(spacing: 10) {
            Button { reader.back() } label: {
                Label(LabListCopy.back, systemImage: "chevron.left").labelStyle(.titleAndIcon)
            }
            .buttonStyle(.ds(.secondary, size: .small))
            .keyboardShortcut(AppShortcut.labStepBack)
            .help(ShortcutLabel.help(LabListCopy.back, AppShortcut.labStepBack))
            .fixedSize()
            HStack(spacing: 4) {
                Text(threadTitle(under: page))
                    .foregroundStyle(DS.Ink.p3)
                    .lineLimit(1)
                Text("›")
                    .foregroundStyle(DS.Ink.p4)
                    .accessibilityHidden(true)
                Text(title(page))
                    .foregroundStyle(DS.Ink.p1)
                    .lineLimit(1)
                    .layoutPriority(1)
            }
            .font(DS.font(.label))
            .frame(maxWidth: .infinity, alignment: .leading)
            Button(LabListCopy.openInKB) { appState.requestOpenKBNote(path(page)) }
                .buttonStyle(.ds(.link, size: .small))
                .fixedSize()
        }
        .padding(.horizontal, 20)
        .padding(.vertical, 8)
    }

    /// The nearest thread under `page`: one opened from a link, else the chosen one. The
    /// findings page has none, so it goes by the Lab's name.
    private func threadTitle(under page: LabReadingPage) -> String {
        for under in reader.stack.pages.prefix(while: { $0 != page }).reversed() {
            if case .thread(let slug) = under { return threadTitle(slug) }
        }
        return reader.base.map { threadTitle($0) } ?? SidebarItem.lab.title
    }

    private func threadTitle(_ slug: String) -> String {
        PlainText.strippingInlineMarkdown(
            lab.list?.threads.first { $0.slug == slug }?.title ?? lab.cachedThread(slug)?.title ?? slug)
    }

    private func title(_ page: LabReadingPage) -> String {
        switch page {
        case .thread(let slug): return threadTitle(slug)
        case .note(let path): return LabNoteTitle.of(path, text: knowledgeBase.index.textByFile[path])
        }
    }

    private func path(_ page: LabReadingPage) -> String {
        switch page {
        case .thread(let slug): return "\(KBLabPages.folder)/\(slug)/\(slug).md"
        case .note(let path): return path
        }
    }

    // MARK: - Pages

    @ViewBuilder
    private func content(_ page: LabReadingPage, isShown: Bool) -> some View {
        switch page {
        case .thread(let slug):
            LabThreadView(slug: slug,
                          initialPhase: LabThreadRefresh.openingPhase(cached: lab.cachedThread(slug)),
                          onBack: { reader.back() },
                          isShown: isShown,
                          isVaultFile: { [index = knowledgeBase.index] in index.namesOnlyAVaultFile($0) })
        case .note(let path):
            if let node = KnowledgeBaseView.findNode(path: path, in: knowledgeBase.tree), node.isEditable {
                KBEditorView(
                    node: node,
                    service: knowledgeBase,
                    writer: writerBox.writer,
                    onOverview: { reader.back() },
                    onOpenLab: nil,
                    onConnections: { [appState] in appState.requestKBConnections($0) },
                    onNavigate: { [reader, knowledgeBase] in reader.follow($0, in: knowledgeBase) },
                    privacy: privacy,
                    changes: privacy?.changes,
                    labUses: lab.uses[path] ?? [],
                    onOpenLabThread: { [reader] in reader.openThread($0) },
                    isShown: isShown
                )
            } else if KnowledgeBaseView.showsLoading(knowledgeBase.state, treeIsEmpty: knowledgeBase.tree.isEmpty) {
                KnowledgeBaseView.LoadingState()
            } else {
                // Renamed or deleted while it was open. Back is in the bar.
                Text(LabListCopy.noteMissing)
                    .dsFont(.headline, .serif)
                    .foregroundStyle(DS.Ink.p2)
                    .multilineTextAlignment(.center)
                    .padding(28)
                    .frame(maxWidth: .infinity, maxHeight: .infinity)
            }
        }
    }
}

/// One page of the pane, on top or covered.
private struct LabPageLayer: ViewModifier {
    let isShown: Bool

    func body(content: Content) -> some View {
        content
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            .opacity(isShown ? 1 : 0)
            .allowsHitTesting(isShown)
            .accessibilityHidden(!isShown)
            .disabled(!isShown)
    }
}

/// A click on a link no note answers to: says so for a moment, at the foot of the page.
private struct LabMissedLinkMessage: View {
    static let seconds = 4

    let name: String

    var body: some View {
        Text(LabListCopy.noteNotFound(name))
            .font(DS.font(.label))
            .foregroundStyle(DS.Ink.p1)
            .padding(.horizontal, 14)
            .padding(.vertical, 9)
            .background(RoundedRectangle(cornerRadius: 10).fill(.regularMaterial))
            .overlay(RoundedRectangle(cornerRadius: 10).strokeBorder(DS.Rule.soft))
            .shadow(radius: 4, y: 1)
            .padding(.bottom, 16)
            .allowsHitTesting(false)
    }
}

/// What a note is called in the pane's bar.
nonisolated enum LabNoteTitle {
    /// The note's top heading, as the engine names a note, else a readable form of its file name.
    static func of(_ path: String, text: String?) -> String {
        var lines = (text ?? "").components(separatedBy: "\n")[...]
        if lines.first?.trimmingCharacters(in: .whitespaces) == "---",
           let end = lines.dropFirst().firstIndex(where: { $0.trimmingCharacters(in: .whitespaces) == "---" }) {
            lines = lines[(end + 1)...]
        }
        var fenced = false
        for line in lines {
            if line.hasPrefix("```") || line.hasPrefix("~~~") { fenced.toggle() }
            guard !fenced, line.hasPrefix("# ") else { continue }
            let title = PlainText.strippingInlineMarkdown(String(line.dropFirst(2)))
                .trimmingCharacters(in: .whitespaces)
            if !title.isEmpty { return title }
        }
        return LabThreadModel.sourceName(path)
    }
}
