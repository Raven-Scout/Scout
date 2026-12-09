import SwiftUI

/// The Daily Briefing's rail: today's meetings and what Scout did (the Scout Digest), as two cards that
/// are always open. `ActionItemsView` puts it beside the action items when the page is wide enough
/// (`BriefingLayout`) and after the list's last section when it is not. It has no write actions, so an
/// earlier day draws it as it is.
///
/// Never an empty card: a card with nothing to show is not drawn, and with neither card the rail is empty.
struct BriefingRail: View {
    let meetings: ActionSection?
    let digest: ActionSection?
    /// The day on screen and today, for the meetings card's title.
    var day: Date = Date()
    var today: Date = Date()
    let openNote: (String) -> Void

    @Environment(\.locale) private var locale

    var body: some View {
        VStack(alignment: .leading, spacing: 22) {
            if let meetings, Self.showsMeetings(meetings) {
                MeetingsCard(
                    section: meetings,
                    title: Self.meetingsTitle(day: day, today: today, locale: locale, calendar: .current),
                    openNote: openNote)
            }
            if let digest, Self.showsDigest(digest) {
                DigestCard(section: digest, openNote: openNote)
            }
        }
    }

    /// Whether the rail draws anything for these sections.
    static func hasContent(meetings: ActionSection?, digest: ActionSection?) -> Bool {
        showsMeetings(meetings) || showsDigest(digest)
    }

    /// A meetings section with a table row or a line of text.
    static func showsMeetings(_ section: ActionSection?) -> Bool {
        guard let section else { return false }
        return section.tables.contains { !$0.rows.isEmpty } || !section.bullets.isEmpty
    }

    /// A digest with a summary or any line under its headings.
    static func showsDigest(_ section: ActionSection?) -> Bool {
        guard let section else { return false }
        let content = DigestContent(section: section)
        return !(content.summary ?? "").isEmpty || !content.files.isEmpty || !content.growth.isEmpty
            || !content.other.isEmpty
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

    /// The clock time in the digest's title, `## 📋 Scout Digest — Dec 9 (14:05)`.
    static func digestTime(title: String) -> String? {
        guard let regex = try? NSRegularExpression(pattern: #"\((\d{1,2}:\d{2})\)"#) else { return nil }
        let matches = regex.matches(in: title, range: NSRange(title.startIndex..., in: title))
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
        let title: String
        let openNote: (String) -> Void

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
                ForEach(Array(section.tables.enumerated()), id: \.offset) { _, table in
                    if let rows = MeetingRow.rows(from: table) {
                        ForEach(rows) { row in
                            meetingRow(row)
                                .overlay(alignment: .top) { if row.id != rows.first?.id { EditorialRule() } }
                        }
                    } else {
                        // A table that is not Time | Meeting | Prep | Status is drawn as it is.
                        MeetingsTableView(tables: [table])
                    }
                }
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
                            Button("Prep") { openNote(note) }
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

    /// What Scout did: the digest's summary, the files that need the reader's attention, and the rest
    /// behind "Show all".
    struct DigestCard: View {
        let section: ActionSection
        let openNote: (String) -> Void

        /// How many files show before "Show all".
        static let filesShown = 3

        @State private var showsAll = false

        var body: some View {
            let content = DigestContent(section: section)
            let hasFiles = !content.files.isEmpty
            // What "Show all" reveals: the files past the first three, the KB growth lines, and the other
            // lines when the files lead the card.
            let hidden = max(0, content.files.count - Self.filesShown) + content.growth.count
                + (hasFiles ? content.other.count : 0)
            VStack(alignment: .leading, spacing: 0) {
                RailCardTitle(title: "What Scout did",
                              note: BriefingRail.digestTime(title: section.title).map { "digest of \($0)" })
                if let summary = content.summary, !summary.isEmpty {
                    InlineMarkdownText(summary)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p2)
                        .lineSpacing(2)
                        .fixedSize(horizontal: false, vertical: true)
                        .padding(.bottom, 6)
                }
                if hasFiles {
                    Text("Needs your attention".uppercased())
                        .font(DS.font(.caption, weight: .medium))
                        .tracking(0.06 * 11)
                        .foregroundStyle(DS.Ink.p4)
                        .padding(.top, 6)
                        .padding(.bottom, 2)
                        .accessibilityLabel("Needs your attention")
                    ForEach(showsAll ? content.files : Array(content.files.prefix(Self.filesShown))) { file in
                        fileRow(file)
                            .overlay(alignment: .top) { if file.id > 0 { EditorialRule() } }
                    }
                } else {
                    lines(content.other)
                }
                if showsAll {
                    if !content.growth.isEmpty {
                        lines(content.growth).padding(.top, 8)
                    }
                    if hasFiles, !content.other.isEmpty {
                        lines(content.other).padding(.top, 8)
                    }
                }
                if hidden > 0 {
                    Button(showsAll ? "Show less" : "Show all (\(hidden))") {
                        withMotion(.easeInOut(duration: 0.15)) { showsAll.toggle() }
                    }
                    .buttonStyle(.ds(.link, size: .small))
                    .padding(.top, 8)
                }
            }
            .editorialCard(padding: 16)
            .accessibilityElement(children: .contain)
        }

        private func fileRow(_ file: DigestContent.FileLine) -> some View {
            VStack(alignment: .leading, spacing: 2) {
                if let note = file.note {
                    Button(file.name) { openNote(note) }
                        .buttonStyle(.ds(.link, size: .small))
                        .help("Open \(file.name)")
                } else {
                    Text(file.name)
                        .font(DS.font(.label, weight: .medium))
                        .foregroundStyle(DS.Ink.p1)
                }
                if !file.reason.isEmpty {
                    InlineMarkdownText(file.reason)
                        .font(DS.font(.caption))
                        .foregroundStyle(DS.Ink.p3)
                        .lineLimit(2)
                }
            }
            .frame(maxWidth: .infinity, alignment: .leading)
            .padding(.vertical, 8)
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
