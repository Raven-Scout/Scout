import SwiftUI

/// The Daily Briefing's rail: today's meetings and what Scout did (the Scout Digest), as two cards that
/// are always open. `ActionItemsView` puts it beside the action items when the page is wide enough
/// (`BriefingLayout`) and after the list's last section when it is not. It has no write actions, so an
/// earlier day draws it as it is.
///
/// Never an empty card: a card with nothing to show is not drawn, and with neither card the rail is empty.
struct BriefingRail: View {
    /// What the rail draws, worked out from the document once (`ActionItemsView` keeps it in state and
    /// rebuilds it when the document changes), never on a body pass.
    struct Content: Equatable {
        /// A meetings table: its rows when it is Time | Meeting | Prep | Status, else the table as it is.
        enum MeetingTable: Equatable {
            case rows([MeetingRow])
            case raw(ActionSection.Table)
        }

        let meetings: ActionSection?
        let meetingTables: [MeetingTable]
        let digest: ActionSection?
        /// The digest split by its headings.
        let digestContent: DigestContent?
        /// The clock time in the digest's title (`digestTime`).
        let digestTime: String?

        static let empty = Content(meetings: nil, digest: nil)

        /// From the day's sections as parsed (`BriefingLayout.railSections`).
        init(sections: [ActionSection]) {
            let rail = BriefingLayout.railSections(sections)
            self.init(meetings: rail.meetings, digest: rail.digest)
        }

        init(meetings: ActionSection?, digest: ActionSection?) {
            self.meetings = meetings
            self.meetingTables = (meetings?.tables ?? []).map { table in
                MeetingRow.rows(from: table).map(MeetingTable.rows) ?? .raw(table)
            }
            self.digest = digest
            self.digestContent = digest.map(DigestContent.init(section:))
            self.digestTime = digest.flatMap { BriefingRail.digestTime(title: $0.title) }
        }

        /// Whether the rail draws anything at all.
        var hasContent: Bool {
            BriefingRail.showsMeetings(meetings) || BriefingRail.showsDigest(digest, content: digestContent)
        }
    }

    let content: Content
    /// The day on screen and today, for the meetings card's title.
    var day: Date = Date()
    var today: Date = Date()
    /// A meeting's prep note, with the meeting's name: opens on the Daily Briefing's page stack.
    let openPrep: (_ note: String, _ meeting: String) -> Void
    /// A digest row's note: opens on the Daily Briefing's page stack.
    let openDigestNote: (String) -> Void
    /// The digest page.
    let openDigest: () -> Void
    /// Another page of the window (the digest card's "All runs in Health").
    var openPage: (SidebarItem) -> Void = { _ in }

    @Environment(\.locale) private var locale

    init(content: Content, day: Date = Date(), today: Date = Date(),
         openPrep: @escaping (_ note: String, _ meeting: String) -> Void,
         openDigestNote: @escaping (String) -> Void, openDigest: @escaping () -> Void,
         openPage: @escaping (SidebarItem) -> Void = { _ in }) {
        self.content = content
        self.day = day
        self.today = today
        self.openPrep = openPrep
        self.openDigestNote = openDigestNote
        self.openDigest = openDigest
        self.openPage = openPage
    }

    init(meetings: ActionSection?, digest: ActionSection?, day: Date = Date(), today: Date = Date(),
         openPrep: @escaping (_ note: String, _ meeting: String) -> Void, openDigestNote: @escaping (String) -> Void,
         openDigest: @escaping () -> Void) {
        self.init(content: Content(meetings: meetings, digest: digest), day: day, today: today, openPrep: openPrep,
                  openDigestNote: openDigestNote, openDigest: openDigest)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            if let meetings = content.meetings, Self.showsMeetings(meetings) {
                MeetingsCard(
                    section: meetings,
                    tables: content.meetingTables,
                    title: Self.meetingsTitle(day: day, today: today, locale: locale, calendar: .current),
                    openPrep: openPrep)
            }
            if let digest = content.digest, let digestContent = content.digestContent,
               Self.showsDigest(digest, content: digestContent) {
                DigestCard(section: digest, content: digestContent, time: content.digestTime,
                           openNote: openDigestNote, openDigest: openDigest, openPage: openPage)
            }
        }
    }

    /// Whether the rail draws anything at all.
    var hasContent: Bool { content.hasContent }

    /// A meetings section with a table row, a line of text, or an archive group.
    static func showsMeetings(_ section: ActionSection?) -> Bool {
        guard let section else { return false }
        return section.tables.contains { !$0.rows.isEmpty } || !section.bullets.isEmpty
            || hasArchive(section)
    }

    /// A digest with a summary, any line under its headings, or an archive group.
    static func showsDigest(_ section: ActionSection?, content: DigestContent?) -> Bool {
        guard let section, let content else { return false }
        return !(content.summary ?? "").isEmpty || !content.files.isEmpty || !content.growth.isEmpty
            || !content.other.isEmpty || hasArchive(section)
    }

    /// Whether a `<details>` group in the section holds anything to draw.
    static func hasArchive(_ section: ActionSection) -> Bool {
        section.collapsed.contains(where: RailArchive.hasContent)
    }

    /// "Meetings today", or "Meetings on 8 Dec" on another day.
    static func meetingsTitle(day: Date, today: Date, locale: Locale, calendar: Calendar) -> String {
        if calendar.isDate(day, inSameDayAs: today) { return "Meetings today" }
        let formatter = DateFormatter()
        formatter.locale = locale
        formatter.calendar = calendar
        formatter.timeZone = calendar.timeZone
        formatter.dateFormat = "d MMM"
        return "Meetings on \(formatter.string(from: day))"
    }

    // A literal pattern, so the force try cannot fail; compiled once, not on every call.
    private static let digestTimePattern = try! NSRegularExpression(pattern: #"\((\d{1,2}:\d{2})\)"#)

    /// The clock time in the digest's title, `## 📋 Scout Digest — Dec 9 (14:05)`.
    static func digestTime(title: String) -> String? {
        let matches = digestTimePattern.matches(in: title, range: NSRange(title.startIndex..., in: title))
        guard let last = matches.last, let range = Range(last.range(at: 1), in: title) else { return nil }
        return String(title[range])
    }
}

/// A rail card's title line: a serif title and a small mono note beside it.
private struct RailCardTitle: View {
    let title: String
    let note: String?

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            Text(title)
                .dsFont(.headline, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .accessibilityAddTraits(.isHeader)
            if let note {
                Text(note)
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
            }
        }
        .padding(.bottom, 8)
    }
}

// The cards are nested in `BriefingRail`: the Changes page already has a `DigestCard`.
extension BriefingRail {
    /// Today's meetings: time, name, the prep note and the status of each.
    struct MeetingsCard: View {
        let section: ActionSection
        /// `section.tables`, each read as meeting rows once (`Content`).
        let tables: [Content.MeetingTable]
        let title: String
        let openPrep: (_ note: String, _ meeting: String) -> Void

        var body: some View {
            VStack(alignment: .leading, spacing: 0) {
                RailCardTitle(title: title, note: ListFolding.count(in: section).map(String.init))
                ForEach(Array(section.bullets.enumerated()), id: \.offset) { _, line in
                    InlineMarkdownText(line)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.bottom, 6)
                }
                ForEach(Array(tables.enumerated()), id: \.offset) { _, table in
                    switch table {
                    case .rows(let rows):
                        ForEach(rows) { row in
                            meetingRow(row)
                                .overlay(alignment: .top) { if row.id != rows.first?.id { EditorialRule() } }
                        }
                    case .raw(let table):
                        // A table that is not Time | Meeting | Prep | Status is drawn as it is.
                        MeetingsTableView(tables: [table])
                    }
                }
                RailArchive(groups: section.collapsed)
            }
            .editorialCard(padding: 16)
            .accessibilityElement(children: .contain)
        }

        private func meetingRow(_ row: MeetingRow) -> some View {
            HStack(alignment: .firstTextBaseline, spacing: 12) {
                Text(row.time)
                    .font(DS.font(.label, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p1)
                    .frame(minWidth: 44, alignment: .leading)
                VStack(alignment: .leading, spacing: 4) {
                    InlineMarkdownText(row.name)
                        .font(DS.font(.body, weight: .medium))
                        .foregroundStyle(DS.Ink.p1)
                        .fixedSize(horizontal: false, vertical: true)
                    HStack(alignment: .firstTextBaseline, spacing: 10) {
                        if let note = row.prepNote {
                            Button("Prep") { openPrep(note, ActionItemsParser.plainSubject(row.name)) }
                                .buttonStyle(.ds(.link, size: .small))
                                .help("Open the prep note")
                                .accessibilityLabel("Prep for \(ActionItemsParser.plainSubject(row.name))")
                        } else {
                            Text("No prep file")
                                .font(DS.font(.caption))
                                .foregroundStyle(DS.Ink.p4)
                        }
                        if !row.status.isEmpty {
                            Text(row.status)
                                .dsTag(.mono)
                        }
                    }
                }
                .frame(maxWidth: .infinity, alignment: .leading)
            }
            .padding(.vertical, 8)
        }
    }

    /// What Scout did: the digest's summary, the first files that need the reader's attention, and a link to
    /// the whole digest on its own page (`DigestPage`). A digest without files shows its lines here.
    struct DigestCard: View {
        let section: ActionSection
        let content: DigestContent
        /// The clock time in the digest's title (`Content.digestTime`).
        let time: String?
        /// A file row's note.
        let openNote: (String) -> Void
        let openDigest: () -> Void
        /// "All runs in Health".
        let openPage: (SidebarItem) -> Void

        /// How many files the card shows; the rest are on the digest page.
        static let filesShown = 3

        /// "Full digest (5)" when the card leaves files out, else "Full digest".
        static func moreLabel(fileCount: Int) -> String {
            fileCount > filesShown ? "Full digest (\(fileCount))" : "Full digest"
        }

        var body: some View {
            VStack(alignment: .leading, spacing: 0) {
                RailCardTitle(title: "What Scout did",
                              note: time.map { "digest of \($0)" })
                if let summary = content.summary, !summary.isEmpty {
                    InlineMarkdownText(summary)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p2)
                        .lineSpacing(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.bottom, 6)
                }
                if !content.files.isEmpty {
                    Text("Needs your attention".uppercased())
                        .font(DS.font(.caption, weight: .medium))
                        .tracking(0.06 * 11)
                        .foregroundStyle(DS.Ink.p4)
                        .padding(.top, 6)
                        .padding(.bottom, 2)
                        .accessibilityLabel("Needs your attention")
                    ForEach(content.files.prefix(Self.filesShown)) { file in
                        DigestFileRow(file: file, lineLimit: 2, open: openNote)
                            .overlay(alignment: .top) { if file.id > 0 { EditorialRule() } }
                    }
                } else {
                    // Nothing leads the card: its lines show here, as well as on the page.
                    lines(content.other)
                    if !content.growth.isEmpty {
                        lines(content.growth).padding(.top, content.other.isEmpty ? 0 : 8)
                    }
                }
                // The prototype's two links under the card, 14 apart.
                HStack(spacing: 14) {
                    link(Self.moreLabel(fileCount: content.files.count), help: "Open the whole Scout Digest",
                         action: openDigest)
                    link("All runs in Health", help: "Open Health") { openPage(.health) }
                }
                .padding(.top, 10)
                RailArchive(groups: section.collapsed)
            }
            .editorialCard(padding: 16)
            .accessibilityElement(children: .contain)
        }

        /// A link with the prototype's trailing "›".
        private func link(_ title: String, help: String, action: @escaping () -> Void) -> some View {
            Button(action: action) {
                HStack(spacing: 4) {
                    Text(title)
                    Image(systemName: "chevron.right")
                        .font(DS.font(.caption2, weight: .semibold))
                        .accessibilityHidden(true)
                }
            }
            .buttonStyle(.ds(.link, size: .small))
            .accessibilityLabel(title)
            .help(help)
        }

        private func lines(_ lines: [String]) -> some View {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(Array(lines.enumerated()), id: \.offset) { _, line in
                    InlineMarkdownText(line)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
        }
    }
}

/// The `<details>` groups of a rail card's section (Meetings files each day's as-run table in one): one
/// closed line per group at the bottom of the card, labelled with the group's summary, opening in place.
/// The same line as an archive block in the list (`SectionView`).
private struct RailArchive: View {
    let groups: [ActionSection.CollapsedGroup]

    /// Groups opened by hand, by id (stable across reparses).
    @State private var opened: Set<UUID> = []

    static func hasContent(_ group: ActionSection.CollapsedGroup) -> Bool {
        !group.tasks.isEmpty || !group.bullets.isEmpty || group.tables.contains { !$0.rows.isEmpty }
    }

    var body: some View {
        let shown = groups.filter(Self.hasContent)
        if !shown.isEmpty {
            VStack(alignment: .leading, spacing: 6) {
                ForEach(shown) { group in
                    archiveGroup(group)
                }
            }
            .padding(.top, 10)
        }
    }

    private func archiveGroup(_ group: ActionSection.CollapsedGroup) -> some View {
        let isOpen = Binding(
            get: { opened.contains(group.id) },
            set: { open in if open { opened.insert(group.id) } else { opened.remove(group.id) } }
        )
        return DisclosureGroup(isExpanded: isOpen) {
            VStack(alignment: .leading, spacing: 0) {
                // Archived rows are drawn as their text: the rail has no write actions.
                ForEach(group.tasks) { task in
                    Text(task.plainSubject)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.vertical, 4)
                }
                ForEach(Array(group.bullets.enumerated()), id: \.offset) { _, bullet in
                    InlineMarkdownText(bullet)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                        .padding(.vertical, 4)
                }
                MeetingsTableView(tables: group.tables)
            }
            .frame(maxWidth: .infinity, alignment: .topLeading)
            .padding(.top, 6)
        } label: {
            Button {
                withMotion(.easeInOut(duration: 0.15)) { isOpen.wrappedValue.toggle() }
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    InlineMarkdownText(group.summary.isEmpty ? "Archived" : group.summary)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p4)
                        .fixedSize(horizontal: false, vertical: true)
                    Spacer(minLength: 0)
                }
                .contentShape(Rectangle())
            }
            .buttonStyle(.plainHit)
            .glossaryHelp(.archived)
            .accessibilityValue(isOpen.wrappedValue ? "Expanded" : "Collapsed")
        }
        .padding(.vertical, 4)
    }
}
