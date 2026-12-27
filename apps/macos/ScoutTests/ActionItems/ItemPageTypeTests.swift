import CoreGraphics
import Testing
@testable import Scout

/// The action item page's reading type, measured against the prototype: its summary is the `.lede`
/// (17px/1.55 serif, full ink) and its context note's text the `.te p` (15px/1.55 serif, full ink).
@MainActor
@Suite("Action item page type")
struct ItemPageTypeTests {
    /// 17px has no role of its own: `.title` (18) is the nearest, ahead of `.headline` (15).
    @Test func theSummaryIsTheLede() {
        #expect(TaskBodyView.lede == .title)
        #expect(TaskBodyView.ledeLineHeight == 1.55)
    }

    @Test func theContextNoteReadsAtTheNotesSize() {
        let page = MarkdownBodyView.Reading.page
        #expect(page.text == .headline)
        #expect(page.lineHeight == 1.55)
        #expect(page.fullInk)
        // Everywhere else a body keeps the size it had.
        #expect(MarkdownBodyView.Reading.standard.text == .body)
        #expect(MarkdownBodyView.Reading.standard.lineHeight == nil)
    }

    /// A line `lineHeight` ems tall over a face whose own line is `natural` ems: the rest is leading.
    @Test func leadingMakesUpTheLineHeight() {
        #expect(DS.leading(pointSize: 15, lineHeight: 1.55, natural: 1.0) == 8)
        #expect(DS.leading(pointSize: 18, lineHeight: 1.55, natural: 1.0) == 10)
        #expect(DS.leading(pointSize: 15, lineHeight: 1.55, natural: 1.19) == 5)
        #expect(DS.leading(pointSize: 15, lineHeight: 1.0, natural: 1.19) == 0)
    }
}
