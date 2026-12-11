import Testing
@testable import Scout

@Suite("Action item summary")
struct ActionItemSummaryTests {
    @Test func trailingArrowLeavesTheLede() {
        for arrow in ["->", "→"] {
            let summary = ActionItemSummary.parse("Ask Priya. · \(arrow) [[people/priya|Priya]]")
            #expect(summary.lede == "Ask Priya.")
            #expect(summary.trailingNote == "people/priya|Priya")
        }
    }

    @Test func inlineLinkStaysInLede() {
        let text = "Ask [[people/priya|Priya]] about the quote."
        #expect(ActionItemSummary.parse(text) == .init(lede: text, trailingNote: nil))
        #expect(ActionItemSummary.parse("Ask -> [[people/priya]] before Friday.").trailingNote == nil)
        #expect(ActionItemSummary.parse("").lede.isEmpty)
    }
}
