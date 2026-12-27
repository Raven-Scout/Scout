import SwiftUI

/// What the digest page draws, from the sections of the body pass that draws it (never the rail's copy,
/// which is refreshed a turn after the document changes).
nonisolated struct DigestPageInput: Equatable {
    /// The digest split by its headings; nil when the day has none, or is not read yet.
    let content: DigestContent?
    /// The clock time in the digest's title (`BriefingRail.digestTime`).
    let time: String?
    /// Whether the day's file is read.
    let loaded: Bool

    /// `sections`: the day as parsed; nil until it is read.
    init(sections: [ActionSection]?) {
        let digest = sections.flatMap { BriefingLayout.railSections($0).digest }
        content = digest.map(DigestContent.init(section:))
        time = digest.flatMap { BriefingRail.digestTime(title: $0.title) }
        loaded = sections != nil
    }
}

/// The whole Scout Digest, on the Daily Briefing's page stack (the prototype's `openDigest`), opened from
/// "Full digest" on the rail card. A header with "Scout Digest", the day and the digest's time; a main
/// column with the summary as its lede, every file to review, the knowledge base's growth and any other
/// line as written; a side column with the ways out to Health and Changes. Read only.
///
/// Each file row opens its note as the next page. Esc goes back one level.
struct DigestPage: View {
    /// The digest split by its headings; nil when the day's file has none.
    let content: DigestContent?
    /// False until the day's file is read: the page then draws only its frame.
    let loaded: Bool
    /// The day on screen, for the header.
    let day: Date
    /// The clock time in the digest's title (`BriefingRail.digestTime`).
    let time: String?
    let crumbs: [BriefingBreadcrumb.Crumb]
    let onBack: () -> Void
    let onCrumb: (BriefingBreadcrumb.Crumb.Target) -> Void
    /// A file row's note, or a wikilink in the digest's text: the note page, over this one.
    let openNote: (String) -> Void
    /// Another page of the window (Health, Changes).
    let openPage: (SidebarItem) -> Void

    @Environment(\.calendar) private var calendar
    @Environment(\.locale) private var locale
    @FocusState private var pageFocused: Bool
    /// Tab brought the keys to the page: only then does its header show the ring (`BriefingPageRing`).
    @State private var keysByTab = false

    var body: some View {
        BriefingPageFrame(crumbs: crumbs, pager: nil, onBack: onBack, onCrumb: onCrumb, onPage: { _ in },
                          scrollsContent: false) {
            if content != nil { header }
        } content: {
            if let content {
                BriefingPageColumns { mainColumn(content) } side: { sideColumn }
            } else if loaded {
                Text("This day's file has no Scout Digest.")
                    .dsFont(.headline, .serif)
                    .foregroundStyle(DS.Ink.p2)
                    .padding(.horizontal, 40)
                    .padding(.top, 28)
            }
        } bar: {
            EmptyView()
        }
        .readOnlyPageKeys($pageFocused, byTab: $keysByTab, onBack: onBack)
        // A wikilink in a reason or a line opens its note here, as a file row does, never on the Knowledge Base.
        .environment(\.openKBNote, StableAction(owner: "digest page") { openNote($0) })
    }

    // MARK: - Header (the prototype's `.mh`)

    private var header: some View {
        BriefingPageHeader(dot: DS.Ink.p3, ringed: pageFocused && keysByTab) {
            Text("Scout Digest")
                .foregroundStyle(DS.Ink.p1)
        } meta: {
            HStack(spacing: 8) {
                Text(BriefingHeaderModel.dayTitle(day, calendar: calendar, locale: locale)).dsTag(.mono)
                if let time {
                    Text("digest of \(time)").dsTag(.mono)
                }
            }
        }
    }

    // MARK: - Main column (the prototype's `.dcol`)

    private func mainColumn(_ content: DigestContent) -> some View {
        VStack(alignment: .leading, spacing: BriefingPageColumns<EmptyView, EmptyView>.mainSpacing) {
            if let summary = content.summary, !summary.isEmpty {
                // The prototype's `.lede`, as the action item page sets its summary.
                InlineMarkdownText(summary)
                    .dsReading(TaskBodyView.lede, lineHeight: TaskBodyView.ledeLineHeight)
                    .foregroundStyle(DS.Ink.p1)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            if !content.files.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        PageSectionLabel("Files to Review")
                        Text("\(content.files.count)")
                            .font(DS.font(.caption))
                            .foregroundStyle(DS.Ink.p3)
                            .accessibilityLabel("\(content.files.count) files")
                    }
                    VStack(alignment: .leading, spacing: 0) {
                        ForEach(content.files) { file in
                            DigestFileRow(file: file, lineLimit: nil, open: openNote)
                                .overlay(alignment: .top) { if file.id > 0 { EditorialRule() } }
                        }
                    }
                    .padding(.horizontal, 16)
                    .padding(.vertical, 4)
                    .editorialCard(padding: 0, cornerRadius: 12)
                }
            }
            if !content.growth.isEmpty {
                VStack(alignment: .leading, spacing: 10) {
                    PageSectionLabel("Knowledge base growth")
                    lines(content.growth)
                        .padding(.horizontal, 16)
                        .padding(.vertical, 10)
                        .editorialCard(padding: 0, cornerRadius: 12)
                }
            }
            if !content.other.isEmpty {
                lines(content.other)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    /// Lines as the digest writes them, in the reading voice (the prototype's `.dgline`).
    private func lines(_ lines: [String]) -> some View {
        VStack(alignment: .leading, spacing: 8) {
            ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                InlineMarkdownText(line)
                    .dsReading(.headline, lineHeight: 1.5)
                    .foregroundStyle(DS.Ink.p2)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
        }
        .frame(maxWidth: .infinity, alignment: .leading)
    }

    // MARK: - Side column (the prototype's `.drail`)

    private var sideColumn: some View {
        VStack(alignment: .leading, spacing: 6) {
            PageLinkRow(title: SidebarItem.health.title, systemImage: SidebarItem.health.systemImage,
                        sublabel: "every run and how it went", opens: .inApp, help: "Open Health") {
                openPage(.health)
            }
            PageLinkRow(title: SidebarItem.changes.title, systemImage: SidebarItem.changes.systemImage,
                        sublabel: "what Scout changed about itself", opens: .inApp, help: "Open Changes") {
                openPage(.changes)
            }
        }
    }
}
