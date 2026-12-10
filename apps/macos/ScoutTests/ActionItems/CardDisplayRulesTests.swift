import Foundation
import Testing
@testable import Scout

@MainActor
@Suite("Card display rules")
struct CardDisplayRulesTests {
    static let expandRules: [(ActionSection.Kind, ActionItemsDisplay.Density)] = [
        (.urgent, .comfortable),
        (.urgent, .compact),
        (.todo, .comfortable),
        (.todo, .compact),
        (.watching, .comfortable),
        (.personal, .comfortable),
        (.neutral, .comfortable),
    ]

    @Test(arguments: expandRules)
    func everyCardStartsClosed(_ kind: ActionSection.Kind, _ density: ActionItemsDisplay.Density) {
        #expect(!TaskCardView.startsExpanded(kind: kind, density: density))
    }

    /// A cross-reference that jumps to a card opens it; every other card, and
    /// one already open, is left alone.
    @Test func aLinkOpensTheCardItPointsAt() {
        let target = ActionItemsParser.stableID("card|target")
        let other = ActionItemsParser.stableID("card|other")
        #expect(TaskCardView.opensForLink(taskID: target, highlighted: target, expanded: false))
        #expect(!TaskCardView.opensForLink(taskID: target, highlighted: target, expanded: true))
        #expect(!TaskCardView.opensForLink(taskID: other, highlighted: target, expanded: false))
        #expect(!TaskCardView.opensForLink(taskID: target, highlighted: nil, expanded: false))
    }

    @Test func refsOffKeepsOnlyTheCarriedChip() {
        let chips = [
            TaskChip(glyph: .linear, label: "PROJ-1234"),
            TaskChip(glyph: .carry, label: "carried Jun 2"),
        ]
        var fields = ActionItemsDisplay.Fields()
        #expect(TaskCardView.visibleChips(chips, fields: fields) == chips)
        fields.refs = false
        #expect(TaskCardView.visibleChips(chips, fields: fields) == [TaskChip(glyph: .carry, label: "carried Jun 2")])
    }
}
