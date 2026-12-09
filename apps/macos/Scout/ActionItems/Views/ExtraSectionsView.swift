import SwiftUI

/// "Also in today's file": the sections a run added outside the contract's standard ones, folded by
/// default. They hold no action items, so there is nothing to check off here, only the text and tables.
struct ExtraSectionsView: View {
    let sections: [ActionSection]

    @State private var isOpen = false

    var body: some View {
        if !sections.isEmpty {
            DisclosureGroup(isExpanded: $isOpen) {
                VStack(alignment: .leading, spacing: 18) {
                    ForEach(sections) { section in
                        sectionBody(section)
                    }
                }
                .frame(maxWidth: .infinity, alignment: .topLeading)
                .padding(.top, 10)
            } label: {
                Button {
                    withMotion(.easeInOut(duration: 0.15)) { isOpen.toggle() }
                } label: {
                    HStack(alignment: .firstTextBaseline, spacing: 8) {
                        Text("Also in today's file")
                            .font(DS.font(.label, weight: .medium))
                            .foregroundStyle(DS.Ink.p2)
                        Text(sections.count == 1 ? "1 section" : "\(sections.count) sections")
                            .font(DS.font(.caption, .mono, weight: .medium))
                            .foregroundStyle(DS.Ink.p4)
                        Spacer(minLength: 0)
                        Text("added by runs, outside the standard sections")
                            .font(DS.font(.caption))
                            .foregroundStyle(DS.Ink.p4)
                    }
                    .contentShape(Rectangle())
                }
                .buttonStyle(.plainHit)
                .accessibilityValue(isOpen ? "Expanded" : "Collapsed")
            }
            .padding(.top, 24)
        }
    }

    private func sectionBody(_ section: ActionSection) -> some View {
        VStack(alignment: .leading, spacing: 6) {
            Text(section.title)
                .font(DS.font(.label, weight: .medium))
                .foregroundStyle(DS.Ink.p2)
            ForEach(Array(section.bullets.enumerated()), id: \.offset) { _, bullet in
                InlineMarkdownText(bullet)
                    .dsFont(.body, .serif)
                    .foregroundStyle(DS.Ink.p3)
                    .fixedSize(horizontal: false, vertical: true)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }
            MeetingsTableView(tables: section.tables)
        }
    }
}
