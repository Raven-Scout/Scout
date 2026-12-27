import SwiftUI

/// A meeting's space ("Work"), the prototype's `.sp`: a small capsule with a dot, in neutral ink. The app has
/// no colour per space, so the dot is the quiet ink rather than the prototype's space colour.
struct SpaceChip: View {
    /// The space's key, as its folder is named ("work").
    let space: String

    var body: some View {
        DSPill(MeetingsCatalog.spaceLabel(space), tone: .neutral, dot: DS.Ink.p3)
            .accessibilityLabel("Space \(MeetingsCatalog.spaceLabel(space))")
    }
}
