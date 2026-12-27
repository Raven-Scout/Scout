import SwiftUI

/// One meeting on the Meetings page (the prototype's `.row` there): when it is, the series' name, its space and
/// what its file holds, and the chevron. The whole row is one button that opens the meeting's page; the page's
/// list takes the keys around it, so the row is not a Tab stop of its own and rings while it is the cursor row.
struct MeetingRowView: View {
    /// "09:30", "Today 09:30" or "Tue, Dec 1".
    let when: String
    let title: String
    /// The space's key ("work").
    let space: String
    /// `MeetingsView.rowTags`.
    let tags: [String]
    /// The list's cursor row.
    let isCursor: Bool
    /// Rung while the list holds the keys (`KeyboardListNavigation.ringed`).
    let isRinged: Bool
    let identifier: String
    let open: () -> Void

    /// The row's own: hover never writes the list's state (#83).
    @State private var hovered = false

    var body: some View {
        Button(action: open) {
            HStack(alignment: .top, spacing: 14) {
                // The prototype's `.mwhen`: a column 96 wide at the standard text size, so the titles line up;
                // it grows with the text size and for a longer time ("Today 09:30-10:00") rather than cut it.
                Text(when)
                    .font(DS.font(.label, .mono, weight: .medium))
                    .foregroundStyle(DS.Ink.p2)
                    .lineLimit(1)
                    .fixedSize()
                    .frame(minWidth: DS.scaled(96), alignment: .leading)
                    .padding(.top, 2)
                VStack(alignment: .leading, spacing: 0) {
                    // The prototype's 15.5 under its series name's 17: `.headline` (15) under the series'
                    // `.title` (18), the nearest sizes the scale has.
                    Text(title)
                        .dsFont(.headline, .serif, weight: .medium)
                        .foregroundStyle(DS.Ink.p1)
                        .lineLimit(1)
                    FlowLayout(spacing: 8, lineSpacing: 6) {
                        SpaceChip(space: space)
                        ForEach(tags, id: \.self) { tag in
                            Text(tag).dsTag(.mono)
                        }
                    }
                    .padding(.top, 8)
                }
                .frame(maxWidth: .infinity, alignment: .leading)
                Text(verbatim: "›")
                    .font(DS.font(.body))
                    .foregroundStyle(DS.Ink.p3)
                    .frame(width: 18, height: 22)
            }
            .padding(.horizontal, 18)
            .padding(.vertical, 14)
            .background(hovered ? DS.Paper.hover : Color.clear)
            .contentShape(Rectangle())
        }
        .buttonStyle(.plainHit) // ds-guard: hit area, the whole row opens its meeting
        .dsContainerItem()
        .onHover { hovered = $0 }
        .dsCursorRing(isRinged, cornerRadius: 8, outset: -2)
        .accessibilityLabel(([title, when, MeetingsCatalog.spaceLabel(space)] + tags).joined(separator: ", "))
        .accessibilityHint("Opens the meeting")
        .accessibilitySelected(isCursor)
        .accessibilityIdentifier(identifier)
    }
}
