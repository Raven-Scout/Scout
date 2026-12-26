import Foundation
import Testing
@testable import Scout

@MainActor
@Suite("Row display rules")
struct RowDisplayRulesTests {
    @Test func refsOffKeepsOnlyTheCarriedChip() {
        let chips = [
            TaskChip(glyph: .linear, label: "PROJ-1234"),
            TaskChip(glyph: .carry, label: "carried Jun 2"),
        ]
        var fields = ActionItemsDisplay.Fields()
        #expect(ActionItemRow.visibleChips(chips, fields: fields) == chips)
        fields.refs = false
        #expect(ActionItemRow.visibleChips(chips, fields: fields) == [TaskChip(glyph: .carry, label: "carried Jun 2")])
    }
}
