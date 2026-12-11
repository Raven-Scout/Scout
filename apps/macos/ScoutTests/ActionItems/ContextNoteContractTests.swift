import Foundation
import Testing
@testable import Scout

@Suite("Context note contract")
struct ContextNoteContractTests {
    private final class FixtureAnchor {}
    private struct Fixture: Decodable {
        let canonical: Case
        let legacy: [Case]
    }
    private struct Case: Decodable {
        struct Fact: Decodable { let label: String; let value: String }
        struct Entry: Decodable { let date: String; let time: String?; let run: String?; let text: String }
        let markdown: String
        let keyFacts: [Fact]
        let timeline: [Entry]
        let prose: String
        let carried: [String]
    }

    @Test func contextNoteMatchesContract() throws {
        let url = try #require(Bundle(for: FixtureAnchor.self).url(forResource: "context-note", withExtension: "json"))
        let fixture = try JSONDecoder().decode(Fixture.self, from: Data(contentsOf: url))
        let formatter = DateFormatter()
        formatter.calendar = ContextNoteContentTests.calendar
        formatter.timeZone = ContextNoteContentTests.calendar.timeZone
        formatter.locale = Locale(identifier: "en_US_POSIX")
        formatter.dateFormat = "yyyy-MM-dd"
        for c in [fixture.canonical] + fixture.legacy {
            let parsed = ContextNoteContent.parse(c.markdown, near: ContextNoteContentTests.near,
                                                  calendar: ContextNoteContentTests.calendar)
            #expect(parsed.keyFacts == c.keyFacts.map { .init(label: $0.label, value: $0.value) })
            #expect(parsed.timeline.count == c.timeline.count)
            for (got, expected) in zip(parsed.timeline, c.timeline) {
                #expect(formatter.string(from: got.date) == expected.date)
                #expect(got.time == expected.time)
                #expect(got.run == expected.run)
                #expect(got.text == expected.text)
            }
            #expect(parsed.prose == c.prose)
            #expect(parsed.carried == c.carried)
        }
    }
}
