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
        /// A meetings table: its rows when it has Time and Meeting columns, else the table as it is.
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

        /// A row's place in the card: its table, then its id in that table (ids are per table).
        struct RowKey: Hashable, Sendable {
            let table: Int
            let row: Int
        }

        /// A row with its place.
        struct KeyedRow: Equatable, Sendable {
            let key: RowKey
            let row: MeetingRow
        }

        /// What `lookup` found for a day's rows.
        struct Found: Equatable, Sendable {
            var spaces: [RowKey: String] = [:]
            var files: [RowKey: String] = [:]
        }

        /// The day these rows are of ("2026-12-09", `ActionItemsDay.stem` of the document's date); nil when
        /// not known. What `lookup` found is only ever kept for the day it was made for.
        let day: String?
        /// The space key of each row's meeting file ("work"); a row whose file is not found has none.
        /// Filled off the main actor (`lookup`), never in a body pass (`withMeetingFiles`).
        private(set) var meetingSpaces: [RowKey: String] = [:]
        /// The vault-relative path of a file found by the row's name and the day, for a row with no Prep
        /// link (`lookup`).
        private(set) var meetingFiles: [RowKey: String] = [:]

        static let empty = Content(meetings: nil, digest: nil)

        /// From the day's sections as parsed (`BriefingLayout.railSections`).
        init(sections: [ActionSection], day: String? = nil) {
            let rail = BriefingLayout.railSections(sections)
            self.init(meetings: rail.meetings, digest: rail.digest, day: day)
        }

        init(meetings: ActionSection?, digest: ActionSection?, day: String? = nil) {
            self.day = day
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

        /// The rows of every table with Time and Meeting columns, with their places.
        var meetingRows: [KeyedRow] {
            meetingTables.enumerated().flatMap { index, table -> [KeyedRow] in
                guard case .rows(let rows) = table else { return [] }
                return rows.map { KeyedRow(key: RowKey(table: index, row: $0.id), row: $0) }
            }
        }

        /// The same content with what `lookup` found.
        func withMeetingFiles(_ found: Found) -> Content {
            var copy = self
            copy.meetingSpaces = found.spaces
            copy.meetingFiles = found.files
            return copy
        }

        /// This content with what `old` found, when `old` is of the same day and the same rows: a read still
        /// to land does not blank the chips. Another day's results are never kept: a recurring row with no
        /// Prep link would open the day before's file.
        func carrying(_ old: Content) -> Content {
            guard day == old.day, meetingRows == old.meetingRows else { return self }
            return withMeetingFiles(.init(spaces: old.meetingSpaces, files: old.meetingFiles))
        }

        /// This content with `found`, when it was looked up for this content's day and rows; else the content
        /// unchanged: a read that lands after the page moved to another day is dropped.
        func applying(_ found: Found, day stem: String, rows: [KeyedRow]) -> Content {
            guard day == stem, meetingRows == rows else { return self }
            return withMeetingFiles(found)
        }

        /// The rail of a loaded day: its day is the document's own date, and what `old` found stays for the
        /// same day (`carrying`).
        static func make(for doc: ActionItemsDocument, carrying old: Content) -> Content {
            Content(sections: doc.sections, day: ActionItemsDay.stem(for: doc.date)).carrying(old)
        }

        /// The row at `key`.
        func row(at key: RowKey) -> MeetingRow? {
            meetingRows.first { $0.key == key }?.row
        }

        /// Whether a row opens a meeting page: it has a Prep link, or a file was found by its name and day.
        func opens(_ key: RowKey) -> Bool {
            guard let row = row(at: key) else { return false }
            return row.prepNote != nil || meetingFiles[key] != nil
        }

        /// The route a row opens; nil for a row that opens nothing.
        func ref(for key: RowKey) -> MeetingRef? {
            guard let row = row(at: key) else { return nil }
            if let ref = MeetingRef(row: row) { return ref }
            return meetingFiles[key].map {
                MeetingRef(target: $0, name: ActionItemsParser.plainSubject(row.name), time: row.time,
                           status: row.status)
            }
        }

        /// What the vault says about `rows` on the day `stem` ("2026-12-09"): a few file checks per row, so
        /// off the main actor. A row's file is its Prep link's, else the one its name and the day make: the
        /// series the meetings registry names so (its alias: "1:1 with Priya" for `priya-1-1`), else the name
        /// as a slug ("Design review" on the 9th: `design-review/2026-12-09`), as the Meetings page names its
        /// series. A one-off meeting that shares a series' name, on a day that series has a file, opens that
        /// file: accepted as is. Nil when the task is cancelled.
        nonisolated static func lookup(rows: [KeyedRow], day stem: String, scoutDirectory: URL) -> Found? {
            var found = Found()
            var registry: [MeetingsCatalog.RegistryRow]?
            for keyed in rows {
                if Task.isCancelled { return nil }
                let row = keyed.row
                let path: String?
                if let prep = row.prepNote {
                    path = MeetingsCatalog.resolve(prep, scoutDirectory: scoutDirectory)
                } else {
                    let name = ActionItemsParser.plainSubject(row.name)
                    // Read once, and only for a row without a Prep link.
                    let rows = registry ?? MeetingsCatalog.registryRows(scoutDirectory: scoutDirectory)
                    registry = rows
                    let slugs = [MeetingsCatalog.registrySlug(named: name, in: rows), MeetingsCatalog.slugified(name)]
                    path = slugs.lazy.compactMap { $0 }.filter { !$0.isEmpty }
                        .compactMap { MeetingsCatalog.resolve("\($0)/\(stem)", scoutDirectory: scoutDirectory) }
                        .first
                    if let path { found.files[keyed.key] = path }
                }
                if let path, let space = MeetingPage.space(of: path) { found.spaces[keyed.key] = space }
            }
            return found
        }
    }

    let content: Content
    /// The day on screen and today, for the meetings card's title.
    var day: Date = Date()
    var today: Date = Date()
    /// A meeting row that opens (`Content.opens`): opens the meeting page on the Daily Briefing's page stack.
    let openMeeting: (Content.RowKey) -> Void
    /// A digest row's note: opens on the Daily Briefing's page stack.
    let openDigestNote: (String) -> Void
    /// The digest page.
    let openDigest: () -> Void
    /// Another page of the window (the digest card's "All runs in Health").
    var openPage: (SidebarItem) -> Void = { _ in }

    @Environment(\.locale) private var locale

    init(content: Content, day: Date = Date(), today: Date = Date(),
         openMeeting: @escaping (Content.RowKey) -> Void,
         openDigestNote: @escaping (String) -> Void, openDigest: @escaping () -> Void,
         openPage: @escaping (SidebarItem) -> Void = { _ in }) {
        self.content = content
        self.day = day
        self.today = today
        self.openMeeting = openMeeting
        self.openDigestNote = openDigestNote
        self.openDigest = openDigest
        self.openPage = openPage
    }

    init(meetings: ActionSection?, digest: ActionSection?, day: Date = Date(), today: Date = Date(),
         openMeeting: @escaping (Content.RowKey) -> Void, openDigestNote: @escaping (String) -> Void,
         openDigest: @escaping () -> Void) {
        self.init(content: Content(meetings: meetings, digest: digest), day: day, today: today,
                  openMeeting: openMeeting, openDigestNote: openDigestNote, openDigest: openDigest)
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            if let meetings = content.meetings, Self.showsMeetings(meetings) {
                MeetingsCard(
                    section: meetings,
                    content: content,
                    title: Self.meetingsTitle(day: day, today: today, locale: locale, calendar: .current),
                    openMeeting: openMeeting)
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
        /// `section.tables`, each read as meeting rows once, and what is known of each row's file.
        let content: Content
        let title: String
        /// A row that opens: opens the meeting page.
        let openMeeting: (Content.RowKey) -> Void

        /// What VoiceOver reads for a row: "Platform standup, 09:30, open the meeting".
        static func rowLabel(_ row: MeetingRow) -> String {
            "\(ActionItemsParser.plainSubject(row.name)), \(row.time), open the meeting"
        }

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
                ForEach(Array(content.meetingTables.enumerated()), id: \.offset) { index, table in
                    switch table {
                    case .rows(let rows):
                        ForEach(rows) { row in
                            let key = Content.RowKey(table: index, row: row.id)
                            MeetingRailRow(row: row, space: content.meetingSpaces[key],
                                           opens: content.opens(key)) { openMeeting(key) }
                                .overlay(alignment: .top) { if row.id != rows.first?.id { EditorialRule() } }
                        }
                    case .raw(let table):
                        // A table without Time and Meeting columns is drawn as it is.
                        MeetingsTableView(tables: [table])
                    }
                }
                RailArchive(groups: section.collapsed)
            }
            .editorialCard(padding: 16)
            .accessibilityElement(children: .contain)
        }
    }

    /// One meeting on the card (the prototype's `.mt`): its time, then its name, the prep line and the space,
    /// and a chevron centred on the row. A row that opens is one button; one that does not is its text.
    struct MeetingRailRow: View {
        let row: MeetingRow
        let space: String?
        let opens: Bool
        let open: () -> Void

        /// This row's own, so a hover redraws this row and nothing around it (#83).
        @State private var hovering = false

        var body: some View {
            if opens {
                Button(action: open) {
                    content.contentShape(Rectangle())
                }
                .buttonStyle(.plainHit)
                .onHover { hovering = $0 }
                .help("Open the meeting")
                .accessibilityLabel(MeetingsCard.rowLabel(row))
                // The space chip is inside the button, so VoiceOver reads the space as the row's value.
                .accessibilityValue(Self.value(space: space, status: row.status))
            } else {
                content.accessibilityElement(children: .combine)
            }
        }

        enum PrepLine: Equatable { case prep, none }

        /// "Prep" for a row that opens a meeting file (a Prep link, or a file found by its name and day),
        /// else "No prep file" (`none`).
        static func prepLine(_ row: MeetingRow, opens: Bool) -> PrepLine {
            opens ? .prep : .none
        }

        /// What VoiceOver reads after the label: "Work, upcoming"; either alone; nothing when neither.
        static func value(space: String?, status: String) -> String {
            [space.map(MeetingsCatalog.spaceLabel), status.trimmingCharacters(in: .whitespaces)]
                .compactMap { $0 }.filter { !$0.isEmpty }.joined(separator: ", ")
        }

        private var content: some View {
            HStack(alignment: .center, spacing: 12) {
                HStack(alignment: .firstTextBaseline, spacing: 12) {
                    // The prototype's `.tm`, 44 wide at the standard text size: it grows with the text size and for
                    // a longer time rather than cut it.
                    Text(row.time)
                        .font(DS.font(.label, .mono, weight: .medium))
                        .foregroundStyle(DS.Ink.p2)
                        .fixedSize()
                        .frame(minWidth: DS.scaled(44), alignment: .leading)
                    VStack(alignment: .leading, spacing: 2) {
                        InlineMarkdownText(row.name)
                            .font(DS.font(.body, weight: .medium))
                            .foregroundStyle(opens && hovering ? DS.Accent.ink : DS.Ink.p1)
                            .fixedSize(horizontal: false, vertical: true)
                        HStack(alignment: .firstTextBaseline, spacing: 8) {
                            if Self.prepLine(row, opens: opens) == .prep {
                                Text("Prep")
                                    .font(DS.font(.caption))
                                    .underline()
                                    .foregroundStyle(DS.Accent.ink)
                            } else {
                                Text("No prep file")
                                    .font(DS.font(.caption))
                                    .foregroundStyle(DS.Ink.p4)
                            }
                            if !row.state.word.isEmpty {
                                Text(row.state.word)
                                    .font(DS.font(.caption))
                                    .foregroundStyle(DS.Ink.p3)
                            }
                        }
                        if let space {
                            SpaceChip(space: space).padding(.top, 2)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .leading)
                }
                if opens {
                    Image(systemName: "chevron.right")
                        .font(DS.font(.caption2))
                        .foregroundStyle(DS.Ink.p3)
                        .accessibilityHidden(true)
                }
            }
            .padding(.vertical, 8)
            // The prototype's `.mt.past`.
            .opacity(Self.isPast(status: row.status) ? DS.Opacity.dimmed : 1)
        }

        /// Done, declined and cancelled meetings are over and dim in the rail.
        static func isPast(status: String) -> Bool {
            let state = MeetingStatus(cell: status)
            return state.isOver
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
        // One button with its own arrow, not a `DisclosureGroup`: on macOS 15 a collapsed group gave
        // accessibility only its triangle, with no label and no summary (CI's runner).
        return VStack(alignment: .leading, spacing: 0) {
            Button {
                withMotion(.easeInOut(duration: 0.15)) { isOpen.wrappedValue.toggle() }
            } label: {
                HStack(alignment: .firstTextBaseline, spacing: 8) {
                    Image(systemName: "chevron.right")
                        .font(DS.font(.caption2, weight: .semibold))
                        .foregroundStyle(DS.Ink.p4)
                        .rotationEffect(.degrees(isOpen.wrappedValue ? 90 : 0))
                        .accessibilityHidden(true)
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
            if isOpen.wrappedValue {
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
            }
        }
        .padding(.vertical, 4)
    }
}
