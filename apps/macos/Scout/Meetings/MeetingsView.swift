import SwiftUI

/// The Meetings page: every meeting series Scout tracks. For now only the header, after the prototype's
/// Meetings page (`.head`: the title, and under it one line of what the page is); the list comes next.
struct MeetingsView: View {
    let scoutDirectory: URL
    /// Bumped when something asks for Meetings, so it closes the pages open over its list.
    let homeRequest: Int

    static let subtitle = "Every meeting series Scout tracks. Each meeting has one file with its prep, your notes and Scout's synthesis."

    var body: some View {
        VStack(spacing: 0) {
            header
            Spacer(minLength: 0)
        }
        .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
        .background(DS.Paper.base)
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 4) {
            Text("Meetings")
                .dsFont(.display, .serif, weight: .medium)
                .foregroundStyle(DS.Ink.p1)
                .fixedSize()
                .accessibilityAddTraits(.isHeader)
            Text(Self.subtitle)
                .dsFont(.label)
                .foregroundStyle(DS.Ink.p3)
                .fixedSize(horizontal: false, vertical: true)
        }
        .padding(.top, 22)
        .padding(.bottom, 14)
        .padding(.horizontal, 22)
        .frame(maxWidth: .infinity, alignment: .leading)
        .background(DS.Paper.base)
        .overlay(alignment: .bottom) { EditorialRule() }
    }
}
