import SwiftUI

/// A section's label with its count in mono beside it, on one baseline: the prototype's `h2.sh`. The Daily
/// Briefing's sections, its "Also in today's file" fold and the Meetings page's blocks draw their headings with it.
struct SectionHeading: View {
    enum Style {
        /// The prototype's `h2.sh`: uppercase, semibold, letter-spacing 0.06 em.
        case caps
        /// The label as written, medium: a quieter heading (the "Also in today's file" fold).
        case plain
    }

    let title: String
    /// "3", "1 section"; nil draws no count.
    let count: String?
    var style: Style = .caps
    /// Hover help on the label alone.
    var help: GlossaryTerm? = nil
    /// VoiceOver reads the label as a heading.
    var isHeader = false

    var body: some View {
        HStack(alignment: .firstTextBaseline, spacing: 8) {
            label
                .foregroundStyle(DS.Ink.p2)
                .glossaryHelp(ifAny: help)
                .accessibilityAddTraits(isHeader ? .isHeader : [])
            if let count {
                Text(count)
                    .font(DS.font(.caption, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p4)
            }
        }
    }

    @ViewBuilder
    private var label: some View {
        switch style {
        case .caps:
            Text(title.uppercased())
                .font(DS.font(.label, weight: .semibold))
                .tracking(0.06 * 12)   // the prototype's `h2.sh`: letter-spacing 0.06em
        case .plain:
            Text(title)
                .font(DS.font(.label, weight: .medium))
        }
    }
}
