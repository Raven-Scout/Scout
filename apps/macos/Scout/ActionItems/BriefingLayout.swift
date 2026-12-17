import CoreGraphics
import Foundation

/// Where the Daily Briefing puts today's meetings and the Scout Digest: a rail beside the action items
/// when the page is wide enough for both, otherwise the rail's cards below the list's last section.
///
/// The page reads only `railBeside(pageWidth:)` into its state, a boolean that flips at one width, so
/// a window resize redraws the page once at the threshold and not on every pixel.
nonisolated enum BriefingLayout {
    static let railWidth: CGFloat = 340
    static let minListWidth: CGFloat = 560

    /// The rail sits beside the list when both fit; otherwise its cards go below the list.
    static func railBeside(pageWidth: CGFloat) -> Bool {
        pageWidth >= minListWidth + railWidth
    }

    /// The sections the rail takes out of the list: today's meetings and the digest. Pass the document as
    /// parsed, so the status filter, a search or the grouping can never empty or duplicate them.
    static func railSections(_ sections: [ActionSection]) -> (meetings: ActionSection?, digest: ActionSection?) {
        (sections.first { $0.kind == .meetings }, sections.first { $0.kind == .digest })
    }

    /// The drawn section "Scout is asking" follows: Today's focus. nil when the day draws none (the file has
    /// no focus, a section chip hides it, the list is one merged section): the block then leads the sections.
    static func sectionBeforeAsking(_ drawn: [ActionSection]) -> UUID? {
        drawn.first { $0.kind == .focus }?.id
    }
}
