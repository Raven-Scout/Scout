import SwiftUI

/// "Also in today's file": the day's sections without action items (`ExtraSections`), folded by default.
/// There is nothing to check off here, only the text, the headings and the tables.
struct ExtraSectionsView: View {
    let sections: [ActionSection]
    /// The day on screen and today, for the title.
    let day: Date
    let today: Date

    @State private var isOpen = false

    static let caption = "sections without action items"

    /// "Also in today's file" on today, "Also in this day's file" on any other day.
    static func title(day: Date, today: Date, calendar: Calendar = .current) -> String {
        calendar.isDate(day, inSameDayAs: today) ? "Also in today's file" : "Also in this day's file"
    }

    var body: some View {
        if !sections.isEmpty {
            // One button with its own arrow, not a `DisclosureGroup`: on macOS 15 a collapsed group gave
            // accessibility only its triangle, with no label, and none of the title or count (CI's runner).
            VStack(alignment: .leading, spacing: 0) {
                Button {
                    withMotion(.easeInOut(duration: 0.15)) { isOpen.toggle() }
                } label: {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Image(systemName: "chevron.right")
                            .font(DS.font(.caption2, weight: .semibold))
                            .foregroundStyle(DS.Ink.p4)
                            .rotationEffect(.degrees(isOpen ? 90 : 0))
                            .accessibilityHidden(true)
                        SectionHeading(title: Self.title(day: day, today: today),
                                       count: sections.count == 1 ? "1 section" : "\(sections.count) sections",
                                       style: .plain)
                        Spacer(minLength: 0)
                        Text(Self.caption)
                            .font(DS.font(.caption))
                            .foregroundStyle(DS.Ink.p4)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plainHit)
                .accessibilityValue(isOpen ? "Expanded" : "Collapsed")
                if isOpen {
                    VStack(alignment: .leading, spacing: 18) {
                        ForEach(sections) { section in
                            sectionBody(section)
                        }
                    }
                    .frame(maxWidth: .infinity, alignment: .topLeading)
                    .padding(.top, 10)
                }
            }
            .padding(.top, 24)
        }
    }

    private func sectionBody(_ section: ActionSection) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(section.title)
                .font(DS.font(.label, weight: .medium))
                .foregroundStyle(DS.Ink.p2)
            ForEach(Array(ExtraSections.lines(of: section).enumerated()), id: \.offset) { _, line in
                switch line {
                case .subhead(let text):
                    InlineMarkdownText(text)
                        .font(DS.font(.caption, weight: .medium))
                        .foregroundStyle(DS.Ink.p2)
                        .padding(.top, 4)
                        .accessibilityAddTraits(.isHeader)
                case .text(let text):
                    InlineMarkdownText(text)
                        .dsFont(.body, .serif)
                        .foregroundStyle(DS.Ink.p3)
                        .fixedSize(horizontal: false, vertical: true)
                        .frame(maxWidth: .infinity, alignment: .leading)
                }
            }
            MeetingsTableView(tables: section.tables)
        }
    }
}
