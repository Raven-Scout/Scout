import SwiftUI

/// The Questions page's slot until the page itself lands: its title, centered.
struct QuestionsPlaceholderPage: View {
    var body: some View {
        Text(SidebarItem.questions.title)
            .dsFont(.display, .serif)
            .foregroundStyle(DS.Ink.p1)
            .frame(maxWidth: .infinity, maxHeight: .infinity)
            .accessibilityAddTraits(.isHeader)
    }
}
